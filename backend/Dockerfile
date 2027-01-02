FROM postgres:16-bookworm

# 1. Install Build Dependencies
RUN apt-get update && apt-get install -y \
    postgresql-server-dev-16 \
    gcc \
    make \
    git \
    build-essential \
    libcurl4-openssl-dev \
    flex \
    bison \
    pkg-config \
    libxml2-dev

# 2. Install pgvector (v0.7.0 is stable)
RUN cd /tmp && \
    git clone --branch v0.7.0 https://github.com/pgvector/pgvector.git && \
    cd pgvector && \
    make && \
    make install

# The next two extensions are built at one named commit each, so that the
# image a person builds on the day they install is the one CI built. Each
# commit was the head of the branch this image has always built from:
# pgsql-http's default branch and AGE's PG16 branch.
#
# To move one, read the branch's head with
#   git ls-remote https://github.com/pramsey/pgsql-http.git HEAD
#   git ls-remote https://github.com/apache/age.git refs/heads/PG16
# put its full SHA in the ARG below, and let CI build the image and run the
# schema and upgrade jobs on it before anyone installs from it. The clone
# must contain the commit: one that a force-push has removed from every
# branch cannot be checked out, and the build stops there.

# 3. Install pgsql-http (default branch, as of 2027-01-02)
ARG PGSQL_HTTP_COMMIT=ee52345b5929f63a3871685f85974f34b5fa8508
RUN cd /tmp && \
    git clone https://github.com/pramsey/pgsql-http.git && \
    cd pgsql-http && \
    git checkout --detach "$PGSQL_HTTP_COMMIT" && \
    test "$(git rev-parse HEAD)" = "$PGSQL_HTTP_COMMIT" && \
    make && \
    make install

# 4. Install Apache AGE (Graph) for PG16 (branch PG16, as of 2027-01-02)
ARG AGE_COMMIT=8c74fd24dd91bba54fdf4793fccd0fb7bd2bb9d8
RUN cd /tmp && \
    git clone https://github.com/apache/age.git && \
    cd age && \
    git checkout --detach "$AGE_COMMIT" && \
    test "$(git rev-parse HEAD)" = "$AGE_COMMIT" && \
    make && \
    make install

# 5. Cleanup to keep image small
RUN rm -rf /tmp/* && \
    apt-get purge -y --auto-remove \
    postgresql-server-dev-16 \
    gcc \
    make \
    git \
    build-essential && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# First-boot initialization. initdb executes *.sql in sorted filename order:
# 000_schema.sql (the frozen v0.1.0 baseline), then migrations 001..NNN, then
# zzz_initdb_stamp.sql records the resulting schema level. Fresh installs and
# upgraded installs therefore converge on the same schema (CI proves it).
COPY schema.sql /docker-entrypoint-initdb.d/000_schema.sql
COPY migrations/ /docker-entrypoint-initdb.d/
