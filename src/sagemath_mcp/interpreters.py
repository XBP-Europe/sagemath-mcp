"""What Maxima and GAP may do with the text Sage sends them (REVIEW_ACTIONS 127).

Sage runs two other interpreters inside the worker process: Maxima, on ECL
(Common Lisp), for calculus, and GAP, through libgap, for groups. Each gets
text. Sage writes most of it from structured objects, but some carries the
caller's strings, and an interpreter that reads text runs whatever the text
says. Maxima has `system()`, writes files (`writefile`, `save`, `stringout`,
`with_stdout`), loads and runs any file (`load`, `batch`), and reaches raw Lisp
through `?name` and `to_lisp()`. GAP has `Exec`, writes files (`PrintTo` with
a file name, `OutputTextFile`), loads kernel modules and can end the process.
None of that meets the validator, the boundary or the process gate: Maxima's
ECL and GAP start programs with `fork`/`exec` from C, below Python's audit
hooks.

So the worker takes those capabilities out of the interpreters themselves, by
definition rather than by reading text, so however the text was written --
built from symbols with `concat`, read by `parse_string`, or reached through a
route nobody has found yet -- what it calls is the refusal:

- Maxima (once `maxima_lib` is imported; Sage imports it lazily): every function
  in `MAXIMA_REFUSED` is replaced, as a Lisp function, as its implementation
  and as a special form, and marked translated so that a later Maxima-language
  definition does not take precedence. The parser refuses `?name`, Maxima's
  door to Lisp. `load` takes only the packages Sage uses and Maxima's
  autoloads (`MAXIMA_PACKAGES`) but `numericalio` (reading and writing data
  files), `draw` and `visualization` (gnuplot) and `tocl` (Lisp). A vetted
  package loads as it always did, `?name` and `batchload` included, and the
  refusals are put back after every load, so a package that defines one keeps
  none: `stringproc` (which `parse_string` autoloads) loads without `opena`,
  `openw` and `openr`, and `dynamics` without `plotdf`.
- GAP: the kernel primitives that start a process, write a file, change the
  directory, load a kernel module or end GAP (`GAP_REFUSED`) are rebound to a
  function that raises. The library functions above them (`Exec`, `PrintTo`,
  `LogTo`, `OutputTextFile`) call those by name, so printing to a string
  stream still works; refusing `PrintTo` itself would refuse GAP's own
  printing. Reading files stays: GAP's library reads its data files
  (`SmallGroup`, `TransitiveGroup`) on first use.

A refused call raises the interpreter's own error, which Sage turns into an
exception in the caller's call. The refusals hold no reference to what they
replace, so there is nothing for GAP's closure introspection or a Maxima
property list to hand back.
"""

from __future__ import annotations

import importlib.util
from typing import Any

from . import conversions

# Maxima functions that start programs, write or read files, reach Lisp, read
# the worker's standard input (its protocol) or end the process.
MAXIMA_REFUSED: tuple[str, ...] = (
    # programs, Lisp, the process
    "$system", "$to_lisp", "$eval_string_lisp", "$quit", "$ed",
    # standard input, which is the worker's protocol
    "$break", "$read", "$readonly", "$debugmode",
    # writing files
    "$writefile", "$appendfile", "$closefile", "$with_stdout", "$stringout", "$save",
    "$tex", "$texend", "$compfile", "$compile", "$compile_file", "$translate_file",
    "$opena", "$openw", "$openr", "$opena_binary", "$openw_binary", "$openr_binary",
    "$adjust_external_format",
    # reading and running files
    "$batch", "$demo", "$run_testsuite", "$printfile", "$directory", "$setup_autoload",
    # gnuplot, xmaxima and geomview: plot functions start them
    "$plot2d", "$plot3d", "$contour_plot", "$julia", "$mandelbrot", "$plotdf", "$ploteq",
    "$gnuplot_close", "$gnuplot_start", "$gnuplot_restart", "$gnuplot_send",
    "$gnuplot_reset", "$gnuplot_replot",
)
# What `load` itself calls to read a package: refused unless a vetted load is
# in progress.
MAXIMA_WHILE_LOADING: tuple[str, ...] = ("$batchload", "$loadfile")
# Packages that may load: those Sage loads (`maxima_lib`'s start-up list,
# `desolve`'s `contrib_ode`, `desolve_rk4`'s `dynamics`, `solve_ineq`'s
# `solve_rat_ineq` and `fourier_elim`) and every autoload in Maxima 5.49 but
# `numericalio`, `draw`, `visualization` and `tocl`.
MAXIMA_PACKAGES: tuple[str, ...] = (
    "linearalgebra", "to_poly_solve", "simplify_sum", "diag", "abs_integrate",
    "contrib_ode", "dynamics", "solve_rat_ineq", "fourier_elim",
    "abramowitz_id", "bffac", "bitwise", "declin", "disol", "eigen", "facexp", "gcdex",
    "genut", "hypergeometric_mac", "lrats", "nusum", "ode2", "orthopoly", "pslq",
    "pwilt", "romberg", "sregex", "stopex", "sym", "trgsmp", "trigrat",
    # `stringproc`, which `parse_string` autoloads, and the files of its
    # directory that its functions load on first use (none opens a file but
    # `opena`, `openw` and `openr`, which are refused)
    "stringproc", "eval_string", "printf", "base64", "cryptools", "md5", "sha1",
    "unicode-sniffer",
)

# GAP's kernel primitives (and a few library functions that use nothing
# else) that start a process, write a file, change the directory, load
# compiled code or end GAP.
GAP_REFUSED: tuple[str, ...] = (
    "Exec", "ExecuteProcess", "CREATE_PTY_IOSTREAM", "EXECUTE_PROCESS_FILE_STREAM",
    "GetByWgetOrCurl",
    "PRINT_TO", "APPEND_TO", "LOG_TO", "INPUT_LOG_TO", "OUTPUT_LOG_TO", "OUTPUT_TEXT_FILE",
    "WRITE_STRING_FILE_NC", "CreateDir", "RemoveDir", "RemoveFile", "SaveWorkspace",
    "SetAlnuthExternalExecutablePermanently", "RestoreAlnuthExternalExecutablePermanently",
    "GAP_chdir", "LOAD_DYN", "LOAD_STAT", "QUIT_GAP", "FORCE_QUIT_GAP", "GAP_EXIT_CODE",
)

GAP_REFUSAL_PREFIX = "sagemcp_refused_"

# Evaluated once per worker by `ecl_eval`; every part is idempotent, so a
# reset may run it again.
_MAXIMA_PROGRAM = r"""
(progn
 (defvar maxima::*sagemcp-loading* nil)
 (defparameter maxima::*sagemcp-refused* '(@REFUSED@))
 (defparameter maxima::*sagemcp-while-loading* '(@WHILE_LOADING@))
 (defparameter maxima::*sagemcp-packages* '(@PACKAGES@))
 (defun maxima::sagemcp-refuse (name)
   (maxima::merror
    (format nil "~a is not offered here: it reaches files, programs or Lisp."
            (string-downcase (subseq (symbol-name name) 1)))))
 (defun maxima::sagemcp-install (s function &optional (impl-too t))
   (setf (symbol-function s) function)
   (let ((impl (get s 'maxima::impl-name)))
     (when (and impl impl-too) (setf (symbol-function impl) function)))
   (when (get s 'maxima::mfexpr*)
     (let ((name s))
       (setf (get s 'maxima::mfexpr*)
             (lambda (form) (declare (ignore form)) (maxima::sagemcp-refuse name)))))
   (setf (get s 'maxima::translated) t)
   (setf (get s 'maxima::sagemcp-refused) t))
 (defun maxima::sagemcp-refuse-all ()
   (dolist (s maxima::*sagemcp-refused*)
     (let ((name s))
       (maxima::sagemcp-install
        s (lambda (&rest args) (declare (ignore args)) (maxima::sagemcp-refuse name))))))
 (defun maxima::sagemcp-package (file)
   (let* ((text (string-downcase
                 (if (symbolp file) (maxima::stripdollar file) (format nil "~a" file))))
          (base (subseq text (1+ (or (position #\/ text :from-end t) -1))))
          (dot (position #\. base :from-end t)))
     (if dot (subseq base 0 dot) base)))
 (defun maxima::sagemcp-vetted (original)
   (lambda (file &rest more)
     (if (or maxima::*sagemcp-loading*
             (member (maxima::sagemcp-package file) maxima::*sagemcp-packages*
                     :test #'string=))
         (unwind-protect
              (let ((maxima::*sagemcp-loading* t)) (apply original file more))
           (unless maxima::*sagemcp-loading* (maxima::sagemcp-refuse-all)))
         (maxima::merror
          (format nil "~a is not offered here: only the packages Sage uses load."
                  (maxima::sagemcp-package file))))))
 (defun maxima::sagemcp-only-while-loading (s original)
   (lambda (&rest args)
     (if maxima::*sagemcp-loading* (apply original args) (maxima::sagemcp-refuse s))))
 (unless (get 'maxima::$load 'maxima::sagemcp-refused)
   (dolist (s '(maxima::$load maxima::$aload_mac maxima::aload))
     (when (fboundp s)
       (setf (symbol-function s) (maxima::sagemcp-vetted (symbol-function s)))
       (setf (get s 'maxima::sagemcp-refused) t)))
   (dolist (s maxima::*sagemcp-while-loading*)
     (when (fboundp s)
       (maxima::sagemcp-install
        s (maxima::sagemcp-only-while-loading s (symbol-function s)) nil)))
   (dolist (s '(maxima::scan-lisp-token maxima::scan-keyword-token))
     (let ((original (symbol-function s)))
       (setf (symbol-function s)
             (lambda ()
               (if maxima::*sagemcp-loading*
                   (funcall original)
                   (maxima::merror "Lisp symbols (?name) are not offered here."))))
       (setf (get s 'maxima::sagemcp-refused) t))))
 (maxima::sagemcp-refuse-all)
 t)
"""

# Called with the list of names; rebinds each bound, non-constant one to a
# function that raises, named so a test can see it without calling it.
_GAP_PROGRAM = r"""function(names)
  local refused, name;
  refused := [];
  for name in names do
    if IsBoundGlobal(name) and not IsConstantGlobal(name) then
      MakeReadWriteGlobal(name);
      UnbindGlobal(name);
      BindGlobal(name, CallFuncList(function(n)
        local refusal;
        refusal := function(arg)
          Error(n, " is not offered here: it starts programs, writes files or ends GAP");
        end;
        SetNameFunction(refusal, Concatenation("@PREFIX@", n));
        return refusal;
      end, [name]));
      Add(refused, name);
    fi;
  od;
  return refused;
end"""


def _lisp_symbols(names: tuple[str, ...]) -> str:
    return " ".join("maxima::" + name.upper() for name in names)


def maxima_program() -> str:
    """The Lisp that confines Maxima, with the three lists filled in."""
    return (
        _MAXIMA_PROGRAM.replace("@REFUSED@", _lisp_symbols(MAXIMA_REFUSED))
        .replace("@WHILE_LOADING@", _lisp_symbols(MAXIMA_WHILE_LOADING))
        .replace("@PACKAGES@", " ".join(f'"{name}"' for name in MAXIMA_PACKAGES))
    )


def gap_program() -> str:
    """The GAP function that rebinds the refused names."""
    return _GAP_PROGRAM.replace("@PREFIX@", GAP_REFUSAL_PREFIX)


def confine_maxima(module: Any) -> None:
    """Confine the Maxima `sage.interfaces.maxima_lib` has started."""
    module.ecl_eval(maxima_program())


def confine_gap(gap: Any) -> list[str]:
    """Rebind GAP's refused primitives; returns the names it rebound."""
    return [str(name) for name in gap.eval(gap_program())(list(GAP_REFUSED))]


def _available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):  # no Sage, or a stand-in without a spec
        return False


def install() -> None:
    """Confine GAP now and Maxima once Sage imports it. Again, on a reset."""
    if _available("sage.interfaces.maxima_lib"):
        conversions.on_import("sage.interfaces.maxima_lib", confine_maxima)
    try:
        from sage.libs.gap.libgap import libgap
    except ImportError:
        return
    confine_gap(libgap)
