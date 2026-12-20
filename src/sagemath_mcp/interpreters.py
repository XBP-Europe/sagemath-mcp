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
  definition does not take precedence. The parser reads `?name`, Maxima's
  door to Lisp, only from a file in Maxima's own installation. `load` (and
  the autoloader) takes only the packages Sage uses and Maxima's autoloads
  (`MAXIMA_PACKAGES`), not `numericalio` (data files), `draw` and
  `visualization` (gnuplot) or `tocl` (Lisp); inside a vetted load, only the
  files those packages load (`MAXIMA_NESTED`, traced from Maxima 5.49). Either
  way the file must be the one Maxima finds in its own installation, and the
  loader is handed that file, so a path, a file in Sage's cache directory or
  a changed search list cannot stand in for it. The refusals are put back
  after every load, so a package that defines one keeps none: `stringproc`
  (which `parse_string` autoloads) loads without `opena`, `openw` and `openr`,
  and `dynamics` without `plotdf`.
- GAP: the kernel primitives that start a process, write a file, change the
  directory, load a kernel module or end GAP (`GAP_REFUSED`) are rebound to a
  function that raises. The library functions above them (`Exec`, `PrintTo`,
  `LogTo`, `OutputTextFile`) call those by name, so printing to a string
  stream still works; refusing `PrintTo` itself would refuse GAP's own
  printing. The line profiler (which opens its file, or `gzip >` in a shell)
  and kernel modules are refused too (`IS_LOADABLE_DYN` answers false, so
  `LoadPackage` skips a package that needs one). Reading stays inside GAP's
  root paths, where its library reads its data on first use (`SmallGroup`,
  `TransitiveGroup`), and Sage's own GAP files (`GAP_GUARDED`), or reads an
  input stream: not the home directory, not GAP's user root, and not
  `*stdin*`, which is the worker's protocol. Those
  guards keep the primitives they replace in closures, so what reads a
  closure's variables (`ContentsLVars`, `ENVI_FUNC`, `BindingsOfClosure`) is
  refused.

A refused call raises the interpreter's own error, which Sage turns into an
exception in the caller's call. The refusals hold no reference to what they
replace. In Maxima, `?name`, `?:name` and `?"name"` are all refused outside
Maxima's own files, and `debugmode` cannot be set by assignment either, since
the debugger reads the worker's standard input; `describe` and `example`,
which prompt on it, are refused.
"""

from __future__ import annotations

import importlib.util
import os
from typing import Any

from . import conversions

# Maxima functions that start programs, write or read files, reach Lisp, read
# the worker's standard input (its protocol) or end the process.
MAXIMA_REFUSED: tuple[str, ...] = (
    # programs, Lisp, the process
    "$system", "$to_lisp", "$eval_string_lisp", "$quit", "$ed",
    # standard input, which is the worker's protocol
    "$break", "$read", "$readonly", "$debugmode", "$describe", "$example",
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
# in progress, and then held to the same files.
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
# What those packages load while they load, traced on Maxima 5.49 (loading each
# package and calling its functions); allowed only inside a vetted load.
MAXIMA_NESTED: tuple[str, ...] = (
    "algutil", "arite", "basic", "chbase", "compatible", "complex_dynamics", "constants",
    "defsystem", "direct", "ecrivain", "elem", "extrabessel", "functs", "gauss", "gosper",
    "gospereq", "hypergeometric", "hyperint", "kak", "kovacicode", "kummer", "lazysolver",
    "lecteur", "load-linearalgebra-lisp-files", "load-sym-lisp-files", "macros",
    "makegosperform", "multmon", "norm", "numerical", "ode1_abel", "ode1_clairaut",
    "ode1_factor", "ode1_lagrange", "ode1_lie", "ode1_nonlinear", "ode1_riccati", "odelin",
    "odeutils", "operations", "opsubst", "partition", "partpol", "permut", "plotdf",
    "pslq_integer_relation", "pui", "resolcayley", "resolv1", "resolvante", "schur",
    "shiftquotient", "simplifying", "solve_rec", "spherodialwave", "sqfr", "sym1",
    "testzeilberger", "to_poly_solve_extra", "treillis", "unwind_protect", "util", "zb_prover",
    "zeilberger", "zeilberger_algorithm", "zeilberger_linear_algebra", "zeilberger_settings",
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
    "GAP_chdir", "LOAD_STAT", "QUIT_GAP", "FORCE_QUIT_GAP", "GAP_EXIT_CODE",
    # opens a saved workspace by name to print its contents (review of #380)
    "DumpWorkspace",
    # the line profiler writes its file with fopen, or through `gzip >` in a
    # shell for a name ending in .gz
    "ACTIVATE_PROFILING",
    # a kernel extension binds primitives of its own, which no list here can
    # name ahead (the io package's IO_fork, IO_execv, IO_unlink)
    "LOAD_DYN",
    # what reads a closure's variables: the read guards below keep the
    # primitives they replace in closures
    "ContentsLVars", "ENVI_FUNC", "BindingsOfClosure",
)
# GAP's kernel primitives that read a file or list a directory, given its
# name: they keep working inside GAP's root paths (its library, packages and
# data, which it reads on first use) and Sage's own GAP files, and nothing
# else -- not the home directory, not `*stdin*`, the worker's protocol. A
# "path" outside is refused; an input stream is read as before (a file's was
# opened through `INPUT_TEXT_FILE`, a string's reads nothing). A "relative"
# name (`READ_GAP_ROOT`) may not climb out with `..` or start at `/` or `~`,
# and is read from the first of the roots that has it, as the kernel would.
# "absent" answers false: no kernel module loads (`LOAD_DYN` is refused), so
# `IsKernelExtensionAvailable` finds none, `LoadKernelExtension` loads none,
# and `LoadPackage` skips a package that needs one, as where it is not built.
# GAP's user root (`~/.gap`) is not among the roots, for any kind: Sage names
# it whether or not it exists, and it may lie where the worker can write.
# A "probe" (whether a path exists, is a directory, is readable) answers false
# outside those roots, and a "resolve" (`GAP_realpath`) fail, as for a path
# that does not exist, so GAP text learns nothing of the rest of the machine,
# and GAP's library, which probes its own, works as before. A "fid" works on
# a file GAP opened, never on GAP's standard streams (ids 0 to 3; a file gets
# 4 or more): in the worker id 0 is its standard input, where the server's
# requests arrive, and 1 to 3 its standard error (the worker writes its replies
# through a descriptor of its own) (follow-up to #370).
GAP_GUARDED: dict[str, str] = {
    "INPUT_TEXT_FILE": "path", "READ": "path", "READ_AS_FUNC": "path", "LIST_DIR": "path",
    # a checksum of a file's contents (`CrcFile`), and the read older GAPs
    # bind: each opens its name itself, `*stdin*` included (review of #380)
    "GAP_CRC": "path", "READ_NORECOVERY": "path",
    # the library's entry, which loads a package's module without asking the
    # probe (final review of #370)
    "IS_LOADABLE_DYN": "absent", "LoadKernelExtension": "absent",
    "READ_GAP_ROOT": "relative",
    "IS_DIR": "probe", "IsExistingFile": "probe", "IsReadableFile": "probe",
    "IsWritableFile": "probe", "IsExecutableFile": "probe", "IsDirectoryPathString": "probe",
    "GAP_realpath": "resolve",
    "READ_LINE_FILE": "fid", "READ_BYTE_FILE": "fid", "READ_ALL_FILE": "fid",
    "READ_STRING_FILE": "fid", "WRITE_BYTE_FILE": "fid", "CLOSE_FILE": "fid",
    "SEEK_POSITION_FILE": "fid", "POSITION_FILE": "fid", "IS_END_OF_FILE": "fid",
    "FD_OF_FILE": "fid",
}
# GAP's standard streams: a file it opens gets the first id after them.
GAP_FIRST_FILE = 4

GAP_REFUSAL_PREFIX = "sagemcp_refused_"
GAP_GUARD_PREFIX = "sagemcp_guarded_"

# Evaluated once per worker by `ecl_eval`, and again on a reset or after an
# interrupted first run: each wrapper carries its own marker and is installed
# once. Every Lisp variable is named `sagemcp-...`, because Maxima declares
# common names special (`name` is), and a `let` over a special variable binds
# it dynamically: a closure over it would find it unbound.
_MAXIMA_PROGRAM = r"""
(progn
 (defvar maxima::*sagemcp-loading* nil)
 (defparameter maxima::*sagemcp-refused* '(@REFUSED@))
 (defparameter maxima::*sagemcp-while-loading* '(@WHILE_LOADING@))
 (defparameter maxima::*sagemcp-packages* '(@PACKAGES@))
 (defparameter maxima::*sagemcp-nested* '(@NESTED@))
 (defparameter maxima::*sagemcp-root*
   (let ((sagemcp-share
           (string-right-trim
            "/" (namestring
                 (truename (concatenate 'string maxima::*maxima-sharedir* "/"))))))
     (subseq sagemcp-share 0 (1+ (position #\/ sagemcp-share :from-end t)))))
 (defun maxima::sagemcp-refuse (sagemcp-symbol)
   (maxima::merror
    (format nil "~a is not offered here: it reaches files, programs or Lisp."
            (string-downcase (subseq (symbol-name sagemcp-symbol) 1)))))
 (defun maxima::sagemcp-install (sagemcp-symbol sagemcp-function)
   (setf (symbol-function sagemcp-symbol) sagemcp-function)
   (let ((sagemcp-impl (get sagemcp-symbol 'maxima::impl-name)))
     (when sagemcp-impl (setf (symbol-function sagemcp-impl) sagemcp-function)))
   (when (get sagemcp-symbol 'maxima::mfexpr*)
     (setf (get sagemcp-symbol 'maxima::mfexpr*)
           (lambda (sagemcp-form)
             (declare (ignore sagemcp-form))
             (maxima::sagemcp-refuse sagemcp-symbol))))
   (setf (get sagemcp-symbol 'maxima::translated) t)
   (setf (get sagemcp-symbol 'maxima::sagemcp-refused) t))
 (defun maxima::sagemcp-refuser (sagemcp-symbol)
   (lambda (&rest sagemcp-args)
     (declare (ignore sagemcp-args))
     (maxima::sagemcp-refuse sagemcp-symbol)))
 (defun maxima::sagemcp-refuse-all ()
   (dolist (sagemcp-symbol maxima::*sagemcp-refused*)
     (maxima::sagemcp-install sagemcp-symbol (maxima::sagemcp-refuser sagemcp-symbol))))
 (defun maxima::sagemcp-text (sagemcp-file)
   (if (stringp sagemcp-file) sagemcp-file (maxima::$sconcat sagemcp-file)))
 (defun maxima::sagemcp-package (sagemcp-file)
   (let* ((sagemcp-text (string-downcase (maxima::sagemcp-text sagemcp-file)))
          (sagemcp-base (subseq sagemcp-text (1+ (or (position #\/ sagemcp-text :from-end t) -1))))
          (sagemcp-dot (position #\. sagemcp-base :from-end t)))
     (if sagemcp-dot (subseq sagemcp-base 0 sagemcp-dot) sagemcp-base)))
 (defun maxima::sagemcp-installed-p (sagemcp-path)
   (let ((sagemcp-true (ignore-errors (probe-file sagemcp-path))))
     (and sagemcp-true (eql 0 (search maxima::*sagemcp-root* (namestring sagemcp-true))))))
 (defparameter maxima::*sagemcp-search*
   (mapcar (lambda (sagemcp-list) (cons sagemcp-list (symbol-value sagemcp-list)))
           '(maxima::$file_search_maxima maxima::$file_search_lisp)))
 (defun maxima::sagemcp-resolve (sagemcp-file sagemcp-lists)
   (let ((sagemcp-text (maxima::sagemcp-text sagemcp-file)))
     (and (not (search ".." sagemcp-text))
          (not (find #\\ sagemcp-text))
          (not (find #\~ sagemcp-text))
          (member (maxima::sagemcp-package sagemcp-file)
                  (if maxima::*sagemcp-loading*
                      (append maxima::*sagemcp-packages* maxima::*sagemcp-nested*)
                      maxima::*sagemcp-packages*)
                  :test #'string=)
          (let ((sagemcp-found
                  (ignore-errors
                   (maxima::$file_search
                    sagemcp-text
                    (apply #'maxima::$append
                           (mapcar (lambda (sagemcp-list)
                                     (cdr (assoc sagemcp-list maxima::*sagemcp-search*)))
                                   sagemcp-lists))))))
            (and (stringp sagemcp-found)
                 (string= (maxima::sagemcp-package sagemcp-found)
                          (maxima::sagemcp-package sagemcp-file))
                 (maxima::sagemcp-installed-p sagemcp-found)
                 sagemcp-found)))))
 (defun maxima::sagemcp-vetted (sagemcp-original sagemcp-lists)
   (lambda (sagemcp-file &rest sagemcp-more)
     (let ((sagemcp-found (maxima::sagemcp-resolve sagemcp-file sagemcp-lists)))
       (if sagemcp-found
           (unwind-protect
                (let ((maxima::*sagemcp-loading* t))
                  (apply sagemcp-original sagemcp-found sagemcp-more))
             (unless maxima::*sagemcp-loading* (maxima::sagemcp-refuse-all)))
           (maxima::merror
            (format nil "~a is not offered here: only the packages Sage uses load."
                    (maxima::sagemcp-package sagemcp-file)))))))
 (defun maxima::sagemcp-only-while-loading (sagemcp-symbol sagemcp-original)
   (lambda (sagemcp-file &rest sagemcp-more)
     (let ((sagemcp-found
             (and maxima::*sagemcp-loading*
                  (maxima::sagemcp-resolve sagemcp-file '(maxima::$file_search_maxima)))))
       (if sagemcp-found
           (apply sagemcp-original sagemcp-found sagemcp-more)
           (maxima::sagemcp-refuse sagemcp-symbol)))))
 (defun maxima::sagemcp-trusted-stream-p ()
   (let ((sagemcp-stream maxima::*parse-stream*))
     (and (typep sagemcp-stream 'file-stream)
          (maxima::sagemcp-installed-p (namestring (pathname sagemcp-stream))))))
 (dolist (sagemcp-entry '((maxima::$load maxima::$file_search_maxima maxima::$file_search_lisp)
                          (maxima::$aload_mac maxima::$file_search_maxima)
                          (maxima::aload maxima::$file_search_lisp)))
   (let ((sagemcp-symbol (car sagemcp-entry)))
     (when (and (fboundp sagemcp-symbol) (not (get sagemcp-symbol 'maxima::sagemcp-wrapped)))
       (setf (symbol-function sagemcp-symbol)
             (maxima::sagemcp-vetted (symbol-function sagemcp-symbol) (cdr sagemcp-entry)))
       (setf (get sagemcp-symbol 'maxima::sagemcp-wrapped) t))))
 (dolist (sagemcp-symbol maxima::*sagemcp-while-loading*)
   (when (and (fboundp sagemcp-symbol) (not (get sagemcp-symbol 'maxima::sagemcp-wrapped)))
     (setf (symbol-function sagemcp-symbol)
           (maxima::sagemcp-only-while-loading sagemcp-symbol (symbol-function sagemcp-symbol)))
     (setf (get sagemcp-symbol 'maxima::sagemcp-wrapped) t)))
 (dolist (sagemcp-symbol
          '(maxima::scan-lisp-token maxima::scan-keyword-token maxima::scan-lisp-string))
   (unless (get sagemcp-symbol 'maxima::sagemcp-wrapped)
     (setf (symbol-function sagemcp-symbol)
           (let ((sagemcp-original (symbol-function sagemcp-symbol)))
             (lambda ()
               (if (maxima::sagemcp-trusted-stream-p)
                   (funcall sagemcp-original)
                   (maxima::merror "Lisp symbols (?name) are not offered here.")))))
     (setf (get sagemcp-symbol 'maxima::sagemcp-wrapped) t)))
 ;; `debugmode: true` turns on the debugger by assignment, without calling
 ;; the refused function, and the debugger reads the worker's standard input.
 (setf (get 'maxima::$debugmode 'maxima::assign)
       (lambda (sagemcp-variable sagemcp-value)
         (declare (ignore sagemcp-variable))
         (when sagemcp-value (maxima::sagemcp-refuse 'maxima::$debugmode))))
 (maxima::sagemcp-refuse-all)
 t)
"""

# Called with the list of names; rebinds each bound, non-constant one to a
# function that raises, named so a test can see it without calling it.
_GAP_PROGRAM = r"""function(names, guarded, extra)
  local refused, name, roots, user, inside, relative, starts, joined, guard, original, error,
        is_string, is_stream, readable, raw_read, position, length, append, is_int;
  # Taken now, and only kernel functions and type filters: GAP text may rebind
  # a global a guard would look up when it runs, or install a method on an
  # operation it would call (a CallFuncList that kept the primitive it was
  # handed, an Error that did nothing, a PositionSublist that found no "..").
  error := Error; is_string := IsString; is_stream := IsInputStream;
  readable := IsReadableFile; raw_read := READ; position := POSITION_SUBSTRING;
  length := LEN_LIST; append := APPEND_LIST_INTR; is_int := IsInt;
  starts := function(text, prefix)
    return length(prefix) <= length(text) and text{[1..length(prefix)]} = prefix;
  end;
  joined := function(first, second)
    local text;
    text := "";
    append(text, first);
    append(text, second);
    return text;
  end;
  refused := [];
  user := fail;
  if IsBound(GAPInfo.UserGapRoot) then
    user := Concatenation(GAPInfo.UserGapRoot, "/");
  fi;
  roots := Filtered(Concatenation(GAPInfo.RootPaths, extra), root -> root <> user);
  inside := function(path)
    local root;
    if not is_string(path) or position(path, "..", 0) <> fail then
      return false;
    fi;
    for root in roots do
      if starts(path, root) then
        return true;
      fi;
    od;
    return false;
  end;
  relative := function(path)
    return is_string(path) and position(path, "..", 0) = fail
           and not starts(path, "/") and not starts(path, "~");
  end;
  guard := function(n, original, kind)
    local guarded_call, absent, is_relative, is_probe, is_resolve, is_fid;
    absent := kind = "absent";
    is_relative := kind = "relative";
    is_probe := kind = "probe";
    is_resolve := kind = "resolve";
    is_fid := kind = "fid";
    guarded_call := function(arg)
      local root, path, found;
      if absent then
        return false;
      fi;
      if is_fid then
        # a file GAP opened, never one of its standard streams (in the worker,
        # the server's requests and its standard error); called directly, by
        # arity: `CallFuncList` is an operation GAP text can install methods
        # on, and only a kernel detail keeps them from being handed the
        # primitive (review of #380)
        if length(arg) >= 1 and is_int(arg[1]) and arg[1] >= @FIRST_FILE@ then
          if length(arg) = 1 then
            return original(arg[1]);
          elif length(arg) = 2 then
            return original(arg[1], arg[2]);
          fi;
        fi;
        return error(n, " is not offered on GAP's standard streams, the worker's own");
      fi;
      if length(arg) = 1 then
        path := arg[1];
        if is_probe or is_resolve then
          if inside(path) then
            return original(path);
          elif is_probe then
            return false;
          fi;
          return fail;
        elif is_relative then
          if relative(path) then
            # read from the first of GAP's roots that has it, as the kernel
            # would, but not from the user root
            for root in roots do
              found := joined(root, path);
              if readable(found) and inside(found) then
                return raw_read(found);
              fi;
            od;
            return false;
          fi;
        elif inside(path) or is_stream(path) then
          return original(path);
        fi;
      fi;
      return error(n, " is not offered here outside GAP's and Sage's own files");
    end;
    SetNameFunction(guarded_call, Concatenation("@GUARD_PREFIX@", n));
    return guarded_call;
  end;
  for name in RecNames(guarded) do
    if IsBoundGlobal(name) and not IsConstantGlobal(name)
       and not StartsWith(NameFunction(ValueGlobal(name)), "@GUARD_PREFIX@") then
      original := ValueGlobal(name);
      MakeReadWriteGlobal(name);
      UnbindGlobal(name);
      BindGlobal(name, guard(name, original, guarded.(name)));
    fi;
  od;
  for name in names do
    if IsBoundGlobal(name) and not IsConstantGlobal(name) then
      MakeReadWriteGlobal(name);
      UnbindGlobal(name);
      BindGlobal(name, CallFuncList(function(n)
        local refusal;
        refusal := function(arg)
          error(n, " is not offered here: it starts programs, writes files or ends GAP");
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
        .replace("@NESTED@", " ".join(f'"{name}"' for name in MAXIMA_NESTED))
    )


def gap_program() -> str:
    """The GAP function that rebinds the refused names."""
    return (
        _GAP_PROGRAM.replace("@PREFIX@", GAP_REFUSAL_PREFIX)
        .replace("@GUARD_PREFIX@", GAP_GUARD_PREFIX)
        .replace("@FIRST_FILE@", str(GAP_FIRST_FILE))
    )


def confine_maxima(module: Any) -> None:
    """Confine the Maxima `sage.interfaces.maxima_lib` has started."""
    module.ecl_eval(maxima_program())


def confine_gap(gap: Any, extra_roots: list[str]) -> list[str]:
    """Guard GAP's reads and rebind its refused primitives; returns the names
    it refused. *extra_roots* are read like GAP's own (Sage's GAP files)."""
    program = gap.eval(gap_program())
    refused = program(list(GAP_REFUSED), dict(GAP_GUARDED), extra_roots)
    return [str(name) for name in refused]


def _sage_gap_files() -> list[str]:
    """Sage's own GAP files, which it reads at runtime (`PSL`'s Hurwitz
    curve module reads `gap/joyner/*.g`)."""
    try:
        from sage.env import SAGE_EXTCODE
    except ImportError:
        return []
    return [os.path.join(SAGE_EXTCODE, "gap", "")] if SAGE_EXTCODE else []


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
    confine_gap(libgap, _sage_gap_files())
