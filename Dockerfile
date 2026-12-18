# Tag AND digest: the tag says which Sage this is, the digest pins the exact
# index so a re-pushed 10.10 cannot change what the release builds on (the
# security allowlists are generated from this Sage and reviewed against it).
# Dependabot's docker ecosystem refreshes the digest; a Sage bump moves the tag
# here, in the setup scripts and in the README badge together (test-enforced).
FROM sagemath/sagemath:10.10@sha256:310dfe23fc786f3a5a06a7b0387c60201ec79b32c0db941b7624505ee5edb565

WORKDIR /workspace

USER root

# Copy only what the wheel build needs -- pyproject, the readme it references,
# and the package. `COPY . /workspace` used to pull the whole repo (tests,
# external_docs, the 100 KB+ review file) into the image and bust this layer's
# cache on every edit to any of them. LICENSE rides along because it belongs in
# the image, though the build does not require it (license is declared inline).
COPY pyproject.toml README.md LICENSE sage-security-floors.txt ./
COPY src ./src

# Install the MCP server into Sage's Python environment, then raise the packages
# the base image ships that have had security fixes since it was built
# (sage-security-floors.txt; `make sage-deps` applies the same floors, so the
# integration suite runs against what this image ships).
RUN sage -python -m pip install --upgrade pip && \
    sage -python -m pip install --no-cache-dir . && \
    sage -python -m pip install --no-cache-dir -r sage-security-floors.txt

# Maxima compiles one of its packages (linearalgebra) the first time Sage
# starts it, 2.7 s, into a home every worker now gets fresh (REVIEW_ACTIONS 128).
# Build it once, inside Sage's own prefix, where workers copy it from and none
# can write. Not under /home/sage/.sage: compose and the chart mount a tmpfs there.
RUN BUILD="$(mktemp -d)" && \
    DOT_SAGE="$BUILD/.sage" sage -python -c "import sage.all, sage.interfaces.maxima_lib" && \
    SEED="$(sage -python -c 'import sys; print(sys.prefix)')/share/sagemath-mcp/maxima-binary" && \
    mkdir -p "$SEED" && cp -r "$BUILD/.sage/maxima/binary/." "$SEED/" && \
    chmod -R a+rX "$SEED" && rm -rf "$BUILD"

# Ensure runtime user owns the workspace.
RUN chown -R sage:sage /workspace

USER sage

# The official MCP registry proves this image belongs to the server it lists by
# reading this label; it must equal `name` in server.json.
LABEL io.modelcontextprotocol.server.name="io.github.XBP-Europe/sagemath-mcp"

# The worker confines itself with Landlock (REVIEW_ACTIONS 128); in this image a
# worker that cannot is refused rather than run unconfined. Set it to 0 to run
# on a host without Landlock (Linux before 5.13).
ENV SAGEMATH_MCP_SECURITY_REQUIRE_LANDLOCK=1

EXPOSE 8314

ENTRYPOINT ["sage", "-python", "-m", "sagemath_mcp.server"]
# `--host 0.0.0.0` binds every interface INSIDE the container's own network
# namespace -- correct here, because who can reach the server is decided by how
# the port is published (the docs publish it on 127.0.0.1). It is not a bind on
# your host. The server has no authentication by default, so do not publish this
# port to a network without either putting an authenticating proxy in front or
# setting SAGEMATH_MCP_HTTP_AUTH_TOKEN=<secret> to require a bearer token (see
# SECURITY.md); the server logs a warning if it binds a non-loopback host with
# neither.
CMD ["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8314"]
