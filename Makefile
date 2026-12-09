# ipcprims Makefile
# GPL-free, cross-platform IPC primitives library
#
# Quick Reference:
#   make help       - Show all available targets
#   make bootstrap  - Install tools (sfetch -> goneat)
#   make check      - Run all quality checks (fmt, lint, test, deny)
#   make fmt        - Format code (cargo fmt)
#   make build      - Build all crates

# Freeze command-line IPCPRIMS_CARGO_TOKEN_FILE before any $(shell ...) evaluation
# (GNU Make 4.4+ exports command-line variables into parse-time $(shell ...) calls).
ifeq ($(origin IPCPRIMS_CARGO_TOKEN_FILE),command line)
override IPCPRIMS_CARGO_TOKEN_FILE := $(value IPCPRIMS_CARGO_TOKEN_FILE)
endif

.PHONY: release-require-tag
.PHONY: all help bootstrap bootstrap-rust-tools bootstrap-force tools goneat-version check check-all test fmt fmt-check lint build clean version install dogfood-cli
.PHONY: doctor doctor-release doctor-env
.PHONY: content-check deps-check surface-scan workflow-pin pr-final
.PHONY: check-windows check-windows-msvc check-windows-gnu check-windows-arm64-msvc
.PHONY: clippy-targets check-unix-clippy
.PHONY: ffi-header build-ffi go-bindings-sync go-bindings-download go-build go-test ts-build ts-test
.PHONY: precommit prepush ci-clippy check-targets npm-publish-prereqs-check planning-hygiene ci-pins-sync ci-pins-check deny audit
.PHONY: msrv
.PHONY: build-release
.PHONY: version-patch version-minor version-major version-set version-sync version-check version-tooling-test
.PHONY: ci release-check release-preflight release-github-preflight release-check-npm-trust release-tooling-test
.PHONY: release-plan-check release-guard-provenance release-guard-tag-version release-guard-tag-version-post
.PHONY: release-guard-downloaded release-guard-checksummed release-require-checksummed release-guard-signed release-guard-uploaded release-guard-remote
.PHONY: release-prepare-tag-message release-tag release-push-tag release-verify-tag release-verify-remote-tag
.PHONY: release-export-pin release-validate-pin release-insert-anchors release-crates-list release-source-check release-crates-dry-run release-crates-publish
.PHONY: release-clean release-find-run release-download release-stage release-stage-anchors release-fetch-anchors release-checksums release-sign release-export-keys
.PHONY: release-verify release-verify-checksums release-verify-signatures release-verify-keys
.PHONY: release-notes release-create-draft release-publish release-publish-registries release-registry-status
.PHONY: release-stage-published release-stage-published-npm release-verify-registries release-pack-npm-redirector release

# Every target that reads the release tag runs its prerequisites serially, so
# release-require-tag (always first) finishes before any other prerequisite.
.NOTPARALLEL: release release-checksums release-stage release-stage-anchors release-fetch-anchors release-find-run release-crates-dry-run release-crates-publish release-download release-export-keys release-github-preflight release-guard-checksummed release-guard-downloaded release-guard-provenance release-guard-remote release-guard-signed release-guard-tag-version release-guard-tag-version-post release-guard-uploaded release-notes release-preflight release-prepare-tag-message release-publish release-publish-registries release-push-tag release-registry-status release-require-checksummed release-sign release-stage-published release-stage-published-npm release-tag release-create-draft release-verify release-verify-registries release-verify-remote-tag release-verify-signatures release-verify-tag

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------

VERSION := $(shell tr -d '\r\n' < VERSION 2>/dev/null || echo "dev")
PYTHON ?= python3

BIN_DIR := $(CURDIR)/bin

SFETCH_VERSION := v0.4.11
GONEAT_VERSION ?= v0.6.5
GONEAT_FORMAT_FAIL_ON ?= medium
CBINDGEN_VERSION := 0.29.2
CARGO_DENY_VERSION := 0.20.2
CARGO_AUDIT_VERSION := 0.22.2
CARGO_EDIT_VERSION := 0.13.8
RUST_STABLE_VERSION ?= $(shell sed -n 's/^stable = "\([^"]*\)"/\1/p' config/ci/pins.toml 2>/dev/null)

SFETCH = $(shell [ -x "$(BIN_DIR)/sfetch" ] && echo "$(BIN_DIR)/sfetch" || command -v sfetch 2>/dev/null)
GONEAT = $(shell command -v goneat 2>/dev/null)

CARGO = cargo
GO_BINDINGS_DIR := bindings/go/ipcprims
TS_BINDINGS_DIR := bindings/typescript
GO_OS := $(shell go env GOOS)
GO_ARCH := $(shell go env GOARCH)
GO_PLATFORM := $(GO_OS)-$(GO_ARCH)

# -----------------------------------------------------------------------------
# Default and Help
# -----------------------------------------------------------------------------

all: check

help: ## Show available targets
	@echo "ipcprims - GPL-free IPC Primitives"
	@echo "Framed-by-default inter-process communication."
	@echo ""
	@echo "Development:"
	@echo "  help            Show this help message"
	@echo "  bootstrap       Install tools (sfetch -> goneat)"
	@echo "  doctor-env      Report shell, platform, and tool availability"
	@echo "  build           Build all crates (debug)"
	@echo "  build-release   Build all crates (release)"
	@echo "  install         Install ipcprims binary to ~/.local/bin"
	@echo "  ffi-header      Generate C header for ipcprims-ffi"
	@echo "  build-ffi       Build ipcprims-ffi static and shared libraries"
	@echo "  go-bindings-sync  Sync generated header + static lib into Go bindings"
	@echo "  go-build        Build Go bindings module"
	@echo "  go-test         Run Go bindings tests"
	@echo "  ts-build        Build TypeScript N-API bindings"
	@echo "  ts-test         Run TypeScript bindings tests"
	@echo "  dogfood-cli     Run end-to-end CLI dogfooding matrix"
	@echo "  clean           Remove build artifacts"
	@echo ""
	@echo "Quality gates:"
	@echo "  check           Run all quality checks (fmt, lint, test, deny)"
	@echo "  check-all       Run all quality and hygiene checks"
	@echo "  ci              Run exactly what CI runs (fmt, clippy, test, deny, version-check)"
	@echo "  test            Run test suite"
	@echo "  fmt             Format code (cargo fmt + goneat)"
	@echo "  lint            Run Rust Clippy and baseline lint through goneat"
	@echo "  precommit       Pre-commit checks (fast: fmt, clippy)"
	@echo "  prepush         Pre-push checks (including pinned CI Rust Clippy)"
	@echo "  ci-clippy       Run the CI Clippy command on the pinned Rust toolchain"
	@echo "  check-targets   Check async Rust peer code for Linux x64/arm64 and Windows x64"
	@echo "  clippy-targets  Lint non-host Linux x64/arm64 and Windows x64 targets"
	@echo "  msrv            Verify build+test on MSRV toolchain (core crates)"
	@echo "  deny            Run cargo-deny license and advisory checks"
	@echo "  audit           Run cargo-audit security scan"
	@echo "  check-windows   Run Windows target cargo checks (no link)"
	@echo "  check-unix-clippy  Alias for clippy-targets"
	@echo ""
	@echo "Release:"
	@echo "  release-preflight  Verify all pre-tag requirements (REQUIRED before tagging)"
	@echo "  release-github-preflight  Verify GitHub rulesets, immutable releases, and publish-npm environment"
	@echo "  release-check-npm-trust   Verify npm trusted publisher setup on all 6 packages"
	@echo "  release-guard-tag-version  Verify tag matches VERSION file"
	@echo "  release-check      Version consistency + package check"
	@echo "  release-clean      Remove dist/release and dist/published contents"
	@echo "  release-find-run   Locate Release workflow run id and attempt for IPCPRIMS_RELEASE_TAG"
	@echo "  release-download   Download CI release payload artifact"
	@echo "  release-stage      Copy notes, stage anchors, verify payload, write checksums"
	@echo "  release-checksums  Generate SHA256SUMS and SHA512SUMS"
	@echo "  release-sign       Sign checksum manifests (minisign + PGP)"
	@echo "  release-export-keys Stage committed public signing keys"
	@echo "  release-verify     Verify checksums, signatures, and keys"
	@echo "  release-notes      Copy release notes to dist"
	@echo "  release-create-draft Create draft GitHub release with every signed asset"
	@echo "  release-publish    Verify remote draft and promote to immutable release"
	@echo "  release-publish-registries Dispatch registry-publish.yml (DRY_RUN=true|false)"
	@echo "  release-verify-registries Verify crates.io, Go proxy, and npm (with SLSA provenance)"
	@echo "  release            Fetch, sign, and create the draft release (remains unpublished)"
	@echo ""
	@echo "Version management:"
	@echo "  version         Print current version"
	@echo "  version-check   Validate version consistency across files"
	@echo "  version-patch   Bump patch version (0.1.0 -> 0.1.1)"
	@echo "  version-minor   Bump minor version (0.1.0 -> 0.2.0)"
	@echo "  version-major   Bump major version (0.1.0 -> 1.0.0)"
	@echo "  version-set     Set explicit version (V=X.Y.Z)"
	@echo "  version-sync    Sync VERSION to Cargo.toml and package.json"
	@echo ""
	@echo "Current version: $(VERSION)"

# -----------------------------------------------------------------------------
# Bootstrap
# -----------------------------------------------------------------------------

bootstrap: ## Install required tools (sfetch -> goneat)
	@echo "Bootstrapping ipcprims development environment..."
	@echo ""
	@if ! command -v curl >/dev/null 2>&1; then \
		echo "[!!] curl not found (required for bootstrap)"; \
		exit 1; \
	fi
	@echo "[ok] curl found"
	@if ! command -v python3 >/dev/null 2>&1; then \
		echo "[!!] python3 not found (Python 3.9+ required for CI pin and archive checks)"; \
		exit 1; \
	fi
	@if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then \
		echo "[!!] python3 >= 3.9 required (found: $$(python3 --version 2>&1))"; \
		exit 1; \
	fi
	@echo "[ok] python3: $$(python3 --version 2>&1)"
	@if ! command -v cargo >/dev/null 2>&1; then \
		echo "[!!] cargo not found (required)"; \
		echo ""; \
		echo "Install Rust toolchain $(RUST_STABLE_VERSION) (see config/ci/pins.toml) via rustup (https://rustup.rs)"; \
		exit 1; \
	fi
	@echo "[ok] cargo: $$(cargo --version)"
	@echo ""
	@mkdir -p "$(BIN_DIR)"
	@if [ ! -x "$(BIN_DIR)/sfetch" ] && ! command -v sfetch >/dev/null 2>&1; then \
		echo "[..] Installing sfetch $(SFETCH_VERSION) (trust anchor)..."; \
		curl -fsSL https://github.com/3leaps/sfetch/releases/download/$(SFETCH_VERSION)/install-sfetch.sh | bash -s -- --tag "$(SFETCH_VERSION)" --dir "$(BIN_DIR)" --yes; \
	else \
		echo "[ok] sfetch already installed"; \
	fi
	@SFETCH_BIN=""; \
	if [ -x "$(BIN_DIR)/sfetch" ]; then SFETCH_BIN="$(BIN_DIR)/sfetch"; \
	elif command -v sfetch >/dev/null 2>&1; then SFETCH_BIN="$$(command -v sfetch)"; fi; \
	if [ -z "$$SFETCH_BIN" ]; then echo "[!!] sfetch installation failed"; exit 1; fi; \
	echo "[ok] sfetch: $$SFETCH_BIN"
	@echo ""
	@SFETCH_BIN=""; \
	if [ -x "$(BIN_DIR)/sfetch" ]; then SFETCH_BIN="$(BIN_DIR)/sfetch"; \
	elif command -v sfetch >/dev/null 2>&1; then SFETCH_BIN="$$(command -v sfetch)"; fi; \
	if [ "$(FORCE)" = "1" ] || ! command -v goneat >/dev/null 2>&1; then \
		echo "[..] Installing goneat $(GONEAT_VERSION) via sfetch (user-space)..."; \
		$$SFETCH_BIN --repo fulmenhq/goneat --tag $(GONEAT_VERSION); \
	else \
		echo "[ok] goneat already installed"; \
	fi
	@if command -v goneat >/dev/null 2>&1; then \
		echo "[ok] goneat: $$(goneat version 2>&1 | head -n1)"; \
	else \
		echo "[!!] goneat installation failed"; exit 1; \
	fi
	@echo ""
	@if command -v go >/dev/null 2>&1; then \
		echo "[..] goneat tools: bootstrap (install pinned)"; \
		goneat doctor tools --config .goneat/tools.yaml --scope bootstrap --install --yes; \
	else \
		echo "[--] go not found; skipping go-install foundation tools"; \
	fi
	@$(MAKE) bootstrap-rust-tools
	@echo ""
	@echo "[ok] Bootstrap complete"

bootstrap-rust-tools: ## Install pinned Rust dev tools and llvm-tools component
	@echo "[..] Checking pinned Rust dev tools..."
	@if ! command -v cargo-deny >/dev/null 2>&1; then \
		echo "[..] Installing cargo-deny $(CARGO_DENY_VERSION)..."; \
		cargo install cargo-deny --version $(CARGO_DENY_VERSION) --locked; \
	else \
		echo "[ok] cargo-deny installed"; \
	fi
	@if ! command -v cargo-audit >/dev/null 2>&1; then \
		echo "[..] Installing cargo-audit $(CARGO_AUDIT_VERSION)..."; \
		cargo install cargo-audit --version $(CARGO_AUDIT_VERSION) --locked; \
	else \
		echo "[ok] cargo-audit installed"; \
	fi
	@if ! cargo set-version -V >/dev/null 2>&1; then \
		echo "[..] Installing cargo-edit $(CARGO_EDIT_VERSION)..."; \
		cargo install cargo-edit --version $(CARGO_EDIT_VERSION) --locked; \
	else \
		echo "[ok] cargo-edit installed"; \
	fi
	@if ! command -v cbindgen >/dev/null 2>&1; then \
		echo "[..] Installing cbindgen $(CBINDGEN_VERSION)..."; \
		cargo install cbindgen --version $(CBINDGEN_VERSION) --locked; \
	else \
		echo "[ok] cbindgen installed"; \
	fi
	@if command -v rustup >/dev/null 2>&1; then \
		if rustup component list --installed 2>/dev/null | grep -q '^llvm-tools'; then \
			echo "[ok] rustup component llvm-tools installed"; \
		else \
			echo "[..] Installing rustup component llvm-tools (for static archive bitcode stripping)..."; \
			rustup component add llvm-tools; \
		fi; \
	elif command -v llvm-objcopy >/dev/null 2>&1 || command -v objcopy >/dev/null 2>&1; then \
		echo "[ok] system objcopy available"; \
	else \
		echo "[!!] neither rustup nor llvm-objcopy/objcopy found (required for make build-ffi)"; \
		exit 1; \
	fi

bootstrap-force: ## Force reinstall all tools
	@$(MAKE) bootstrap FORCE=1

# -----------------------------------------------------------------------------
# Environment Doctor
# -----------------------------------------------------------------------------

doctor: ## Report host tool versions against the recommended minimums (DOCTOR_SCOPE=release|dev)
	@./scripts/doctor.sh $(or $(DOCTOR_SCOPE),release)

doctor-release: ## Report host tool versions for the release ceremony scope
	@./scripts/doctor.sh release

doctor-env: ## Report shell, platform, and tool availability
	@echo "== Environment Report =="
	@echo ""
	@echo "Shell:    $$SHELL (pid $$$$)"
	@echo "OS:       $$(uname -s)"
	@echo "Arch:     $$(uname -m)"
	@echo "Make:     $(MAKE) ($(MAKE_VERSION))"
	@echo ""
	@echo "-- Rust --"
	@if command -v rustc >/dev/null 2>&1; then \
		echo "[ok] rustc: $$(rustc --version)"; \
		echo "     target: $$(rustc -vV | grep host | awk '{print $$2}')"; \
	else \
		echo "[!!] rustc not found"; \
	fi
	@if command -v cargo >/dev/null 2>&1; then \
		echo "[ok] cargo: $$(cargo --version)"; \
	else \
		echo "[!!] cargo not found"; \
	fi
	@echo ""
	@echo "-- Node.js --"
	@if command -v node >/dev/null 2>&1; then \
		echo "[ok] node: $$(node --version) ($$(node -p process.arch))"; \
	else \
		echo "[!!] node not found"; \
	fi
	@if command -v npm >/dev/null 2>&1; then \
		echo "[ok] npm: $$(npm --version)"; \
	else \
		echo "[!!] npm not found"; \
	fi
	@if command -v fnm >/dev/null 2>&1; then \
		echo "[ok] fnm: $$(fnm --version 2>&1 | head -1)"; \
		echo "     FNM_ARCH=$${FNM_ARCH:-<unset>}"; \
	else \
		echo "[--] fnm not found (optional)"; \
	fi
	@echo ""
	@echo "-- Go & Python --"
	@if command -v go >/dev/null 2>&1; then \
		echo "[ok] go: $$(go version)"; \
	else \
		echo "[!!] go not found"; \
	fi
	@if command -v python3 >/dev/null 2>&1; then \
		echo "[ok] python3: $$(python3 --version 2>&1) ($$(command -v python3))"; \
	else \
		echo "[!!] python3 not found (Python 3.9+ required)"; \
	fi
	@SYSROOT="$$(rustc --print sysroot 2>/dev/null || true)"; \
	SYS_OBJCOPY=""; \
	if [ -n "$$SYSROOT" ] && [ -d "$$SYSROOT/lib/rustlib" ]; then \
		SYS_OBJCOPY="$$(find "$$SYSROOT/lib/rustlib" -maxdepth 3 \( -name 'llvm-objcopy*' -o -name 'rust-objcopy*' \) 2>/dev/null | head -n 1 || true)"; \
	fi; \
	if command -v llvm-objcopy >/dev/null 2>&1; then \
		echo "[ok] objcopy: $$(command -v llvm-objcopy)"; \
	elif [ -n "$$SYS_OBJCOPY" ]; then \
		echo "[ok] objcopy: $$SYS_OBJCOPY"; \
	elif command -v objcopy >/dev/null 2>&1; then \
		echo "[ok] objcopy: $$(command -v objcopy)"; \
	else \
		echo "[!!] objcopy MISSING (run: rustup component add llvm-tools)"; \
	fi
	@echo ""
	@echo "-- Foundation Tools --"
	@for tool in goneat sfetch cargo-deny cargo-audit cbindgen prettier biome yamlfmt yamllint actionlint checkmake rg jq yq; do \
		if command -v $$tool >/dev/null 2>&1; then \
			printf "[ok] %-14s %s\n" "$$tool" "$$(command -v $$tool)"; \
		else \
			printf "[!!] %-14s MISSING\n" "$$tool"; \
		fi; \
	done
	@echo ""
	@echo "== End Report =="

# -----------------------------------------------------------------------------
# Quality Gates
# -----------------------------------------------------------------------------

goneat-version: ## Print PATH goneat vs Makefile pin
	@if ! command -v goneat >/dev/null 2>&1; then \
		echo "[!!] goneat not found (run 'make bootstrap')"; \
		exit 1; \
	fi
	@echo "[ok] goneat: $$(goneat version 2>&1 | head -n1)"
	@echo "[ok] Makefile GONEAT_VERSION=$(GONEAT_VERSION)"

check: fmt-check lint test deps-check content-check release-source-check deny ## Run all quality checks
	@echo "[ok] All quality checks passed"

check-all: check release-plan-check version-check version-tooling-test npm-publish-prereqs-check planning-hygiene surface-scan ## Run all quality and hygiene checks
	@echo "[ok] All repository checks passed"

surface-scan: ## Public-surface scan (tree, commit messages, PR text, branch) when LIMENSAFE_CATALOG_PATH is set
	@PYTHON=$(PYTHON) ./scripts/surface-scan.sh

content-check: ## Refuse local paths, private keys, tokens and commit markers in tracked files
	@$(PYTHON) -I -B scripts/content-check.py

deps-check: ## Verify ipcprims remains a leaf repository (no sibling prims or fulmen dependencies)
	@./scripts/deps-check.sh

workflow-pin: ## Verify every workflow matches its reviewed digest, CI pins, and read-only policy (needs IPCPRIMS_YAMLPRIMS_BIN)
	@$(PYTHON) -I -B scripts/release-workflow-pin.py check
	@bash scripts/workflow-permissions.test.sh
	@$(PYTHON) -I -B scripts/check-ci-pins.py check

test: ## Run test suite
	@echo "Running tests..."
	$(CARGO) test --workspace --all-features
	@echo "[ok] Tests passed"

fmt: ## Format code (cargo fmt + goneat assess format --fix)
	@echo "Formatting Rust..."
	$(CARGO) fmt --all
	@if command -v goneat >/dev/null 2>&1; then \
		echo "Formatting markdown, YAML, JSON (goneat assess format --fix)..."; \
		goneat assess --categories format --fix --fail-on $(GONEAT_FORMAT_FAIL_ON) --ci-summary --log-level warn --output /dev/null; \
	else \
		echo "[!!] goneat not found — skipping non-Rust formatting (run 'make bootstrap')"; \
	fi
	@if command -v shfmt >/dev/null 2>&1; then \
		echo "Formatting shell scripts (shfmt)..."; \
		shfmt -w $$(git ls-files '*.sh'); \
	fi
	@echo "[ok] Formatting complete"

fmt-check: goneat-version ## Check formatting without modifying
	@echo "Checking Rust formatting..."
	$(CARGO) fmt --all -- --check
	@echo "Checking markdown, YAML, JSON formatting (goneat assess format)..."
	goneat assess --categories format --check --fail-on $(GONEAT_FORMAT_FAIL_ON) --ci-summary --log-level warn --output /dev/null
	@echo "[ok] Formatting check passed"

lint: goneat-version ci-pins-check ## Run linting (cargo clippy + CI pin check + goneat lint)
	@echo "Linting Rust..."
	RUSTFLAGS="-Dwarnings" $(CARGO) clippy --workspace --all-targets --all-features -- -D warnings
	@bash scripts/check-npm-trusted-publish-runtime.sh
	@echo "Linting YAML, shell, workflows..."
	goneat assess --categories lint --check --fail-on medium --ci-summary --log-level warn --output /dev/null
	@echo "[ok] Linting passed"

ci-pins-sync: ## Propagate config/ci/pins.toml markers across GitHub workflows
	@python3 -I -B scripts/check-ci-pins.py sync

ci-pins-check: ## Verify workflow pins, runner labels, and Rust versions match config/ci/pins.toml
	@python3 -I -B scripts/check-ci-pins.py check
	@python3 -I -B scripts/test_check_ci_pins.py

check-windows: check-windows-msvc check-windows-gnu check-windows-arm64-msvc ## Run Windows target cargo checks (no link)
	@echo "[ok] Windows target checks passed"

check-windows-msvc: ## Windows target check: x86_64-pc-windows-msvc (foundation crates only)
	@echo "Checking Windows target (x86_64-pc-windows-msvc)..."
	rustup target add x86_64-pc-windows-msvc
	RUSTFLAGS="-Dwarnings" $(CARGO) check -p ipcprims-transport -p ipcprims-frame --all-targets --target x86_64-pc-windows-msvc
	@echo "[ok] x86_64-pc-windows-msvc check passed"

check-windows-gnu: ## Windows target check: x86_64-pc-windows-gnu (foundation crates only)
	@echo "Checking Windows target (x86_64-pc-windows-gnu)..."
	rustup target add x86_64-pc-windows-gnu
	RUSTFLAGS="-Dwarnings" $(CARGO) check -p ipcprims-transport -p ipcprims-frame --all-targets --target x86_64-pc-windows-gnu
	@echo "[ok] x86_64-pc-windows-gnu check passed"

check-windows-arm64-msvc: ## Windows target check: aarch64-pc-windows-msvc (foundation crates only)
	@echo "Checking Windows target (aarch64-pc-windows-msvc)..."
	rustup target add aarch64-pc-windows-msvc
	RUSTFLAGS="-Dwarnings" $(CARGO) check -p ipcprims-transport -p ipcprims-frame --all-targets --target aarch64-pc-windows-msvc
	@echo "[ok] aarch64-pc-windows-msvc check passed"

check-unix-clippy: clippy-targets ## Compatibility alias for non-host target Clippy

msrv: ## Verify build with Minimum Supported Rust Version (1.88, core crates)
	@echo "Checking MSRV (core crates at 1.88)..."
	@if rustup run 1.88.0 cargo --version >/dev/null 2>&1; then \
		rustup run 1.88.0 cargo build -p ipcprims-transport --features async --all-targets && \
		rustup run 1.88.0 cargo test -p ipcprims-transport --features async --all-targets && \
		rustup run 1.88.0 cargo build -p ipcprims-frame --features async --all-targets && \
		rustup run 1.88.0 cargo test -p ipcprims-frame --features async --all-targets && \
		rustup run 1.88.0 cargo build -p ipcprims-schema --all-targets && \
		rustup run 1.88.0 cargo test -p ipcprims-schema --all-targets && \
		rustup run 1.88.0 cargo build -p ipcprims-peer --features async,schema --all-targets && \
		rustup run 1.88.0 cargo test -p ipcprims-peer --features async,schema --all-targets && \
		rustup run 1.88.0 cargo build -p ipcprims-ffi --all-targets && \
		rustup run 1.88.0 cargo test -p ipcprims-ffi --all-targets && \
		rustup run 1.88.0 cargo build -p ipcprims --no-default-features --features peer,schema,async --all-targets && \
		rustup run 1.88.0 cargo test -p ipcprims --no-default-features --features peer,schema,async --all-targets; \
	else \
		echo "[!!] Rust 1.88.0 toolchain not installed. Install with:"; \
		echo "  rustup toolchain install 1.88.0"; \
		exit 1; \
	fi
	@echo "[ok] MSRV check passed (core crates at 1.88)"

deny: ## Run cargo-deny license and advisory checks
	@echo "Running cargo-deny..."
	@if command -v cargo-deny >/dev/null 2>&1; then \
		cargo-deny check; \
	else \
		echo "[!!] cargo-deny not found (run 'make bootstrap')"; \
		exit 1; \
	fi
	@echo "[ok] cargo-deny passed"

audit: ## Run cargo-audit security scan
	@echo "Running cargo-audit..."
	@if command -v cargo-audit >/dev/null 2>&1; then \
		cargo-audit audit; \
	else \
		echo "[!!] cargo-audit not found (run 'make bootstrap')"; \
		exit 1; \
	fi
	@echo "[ok] cargo-audit passed"

# -----------------------------------------------------------------------------
# Build
# -----------------------------------------------------------------------------

build: ## Build all crates (debug)
	@echo "Building (debug)..."
	$(CARGO) build --workspace
	@echo "[ok] Build complete"

build-release: ## Build all crates (release)
	@echo "Building (release)..."
	$(CARGO) build --workspace --release
	@echo "[ok] Release build complete"

ffi-header: ## Generate C header from ipcprims-ffi
	@echo "Generating FFI header..."
	@mkdir -p crates/ipcprims-ffi/include
	@if command -v cbindgen >/dev/null 2>&1; then \
		cbindgen --config cbindgen.toml --crate ipcprims-ffi --output crates/ipcprims-ffi/include/ipcprims.h; \
		echo "[ok] Generated crates/ipcprims-ffi/include/ipcprims.h"; \
	else \
		echo "[!!] cbindgen not found (cargo install cbindgen --version $(CBINDGEN_VERSION) --locked)"; \
		exit 1; \
	fi

FFI_BUILD_RESOLVE_PY := import json,os,sys; msgs=[json.loads(l) for l in sys.stdin if l.strip()]; ok=any(m.get("reason")=="build-finished" and m.get("success") is True for m in msgs); out=[f for m in msgs if m.get("reason")=="compiler-artifact" and m.get("target",{}).get("name") in ("ipcprims_ffi","ipcprims-ffi") and "staticlib" in m.get("target",{}).get("crate_types",[]) for f in m.get("filenames",[]) if f.replace("\\","/").rsplit("/",1)[-1] in ("libipcprims_ffi.a","ipcprims_ffi.lib")]; sys.exit(1) if (not ok or len(out)!=1 or not os.path.isfile(out[0])) else print(out[0])

build-ffi: ffi-header ## Build FFI library artifacts
	@echo "Building ipcprims-ffi..."
	@set -eu; \
	static_lib="$$($(CARGO) build --release -p ipcprims-ffi --message-format=json-render-diagnostics | \
		python3 -I -B -c '$(FFI_BUILD_RESOLVE_PY)')" && \
	case "$$static_lib" in \
		*.a) \
			bash scripts/strip-ffi-bitcode.sh "$$static_lib" && \
			echo "[ok] Built $$static_lib (bitcode-stripped) and shared library variants" ;; \
		*.lib) \
			echo "[ok] Built $$static_lib (MSVC staticlib; Go cgo bitcode strip skipped) and shared library variants" ;; \
		*) \
			echo "[!!] Unexpected FFI staticlib artifact: $$static_lib" >&2; \
			exit 1 ;; \
	esac

go-bindings-sync: build-ffi ## Sync FFI header + static lib into Go bindings
	@echo "Syncing FFI artifacts for Go ($(GO_PLATFORM))..."
	@set -eu; \
	static_lib="$$($(CARGO) build --release -p ipcprims-ffi --message-format=json-render-diagnostics | \
		python3 -I -B -c '$(FFI_BUILD_RESOLVE_PY)')" && \
	case "$$static_lib" in \
		*.a) ;; \
		*) \
			echo "[!!] Go cgo bindings require a GNU static archive (.a), got $$static_lib (on Windows use x86_64-pc-windows-gnu)" >&2; \
			exit 1 ;; \
	esac && \
	mkdir -p "$(GO_BINDINGS_DIR)/include" "$(GO_BINDINGS_DIR)/lib/local/$(GO_PLATFORM)" "$(GO_BINDINGS_DIR)/lib/$(GO_PLATFORM)" && \
	cp crates/ipcprims-ffi/include/ipcprims.h "$(GO_BINDINGS_DIR)/include/ipcprims.h" && \
	cp "$$static_lib" "$(GO_BINDINGS_DIR)/lib/local/$(GO_PLATFORM)/libipcprims_ffi.a" && \
	bash scripts/strip-ffi-bitcode.sh "$(GO_BINDINGS_DIR)/lib/local/$(GO_PLATFORM)/libipcprims_ffi.a" && \
	echo "[ok] Synced Go binding artifacts from $$static_lib into $(GO_BINDINGS_DIR)"

go-bindings-download: ## Download prebuilt Go FFI archives/header from a completed go-bindings.yml run (RUN_ID=<id>, optional COMMIT=<sha>)
	@test -n "$(RUN_ID)" || { echo "error: RUN_ID=<go-bindings.yml run id> is required" >&2; exit 1; }
	@./scripts/sync-go-prebuilt-artifacts.sh "$(RUN_ID)" $(if $(COMMIT),--commit "$(COMMIT)")

go-build: go-bindings-sync ## Build Go bindings
	@echo "Building Go bindings..."
	@cd $(GO_BINDINGS_DIR) && go build ./...
	@echo "[ok] Go bindings build complete"

go-test: go-bindings-sync ## Run Go bindings tests
	@echo "Running Go bindings tests..."
	@cd $(GO_BINDINGS_DIR) && go test ./...
	@echo "[ok] Go bindings tests passed"

ts-build: ## Build TypeScript bindings
	@echo "Building TypeScript bindings..."
	@cargo build -p ipcprims-napi
	@cd $(TS_BINDINGS_DIR) && npm ci --ignore-scripts && npm run build:native
	@echo "[ok] TypeScript bindings build complete"

ts-test: ## Run TypeScript bindings tests
	@echo "Running TypeScript bindings tests..."
	@cd $(TS_BINDINGS_DIR) && npm ci --ignore-scripts && npm test && npm run typecheck
	@echo "[ok] TypeScript bindings tests passed"

clean: ## Remove build artifacts
	@echo "Cleaning..."
	$(CARGO) clean
	@rm -rf bin/
	@echo "[ok] Clean complete"

# -----------------------------------------------------------------------------
# Install
# -----------------------------------------------------------------------------

INSTALL_BINDIR ?= $(HOME)/.local/bin

install: build-release ## Install ipcprims binary to INSTALL_BINDIR
	@echo "Installing ipcprims to $(INSTALL_BINDIR)..."
	@mkdir -p "$(INSTALL_BINDIR)"
	@cp target/release/ipcprims "$(INSTALL_BINDIR)/ipcprims"
	@chmod 755 "$(INSTALL_BINDIR)/ipcprims"
	@echo "[ok] Installed ipcprims to $(INSTALL_BINDIR)/ipcprims"

dogfood-cli: ## Run end-to-end CLI dogfooding matrix
	@echo "Running CLI dogfooding matrix..."
	@bash scripts/dogfood/cli-matrix.sh
	@echo "[ok] CLI dogfooding matrix passed"

# -----------------------------------------------------------------------------
# Pre-commit / Pre-push Hooks
# -----------------------------------------------------------------------------

precommit: fmt-check lint ## Run pre-commit checks (fast)
	@echo "[ok] Pre-commit checks passed"

# Direct Cargo Clippy fills goneat's Rust lint configuration gap (all-targets,
# all-features, deny-warnings, and pinned CI toolchain from config/ci/pins.toml).
ci-clippy: ## Run the CI Clippy command against the pinned Rust toolchain
	@test -n "$(RUST_STABLE_VERSION)" || { echo "[!!] RUST_STABLE_VERSION is empty (check config/ci/pins.toml)"; exit 1; }
	@if ! rustup run "$(RUST_STABLE_VERSION)" cargo --version >/dev/null 2>&1; then \
		rustup toolchain install "$(RUST_STABLE_VERSION)" --profile minimal --component clippy --no-self-update; \
	else \
		rustup component add --toolchain "$(RUST_STABLE_VERSION)" clippy >/dev/null 2>&1 || true; \
	fi
	RUSTFLAGS="-Dwarnings" rustup run "$(RUST_STABLE_VERSION)" cargo clippy --workspace --all-targets --all-features -- -D warnings

check-targets: ## Check async peer transport on cross-platform CI targets
	@for target in x86_64-unknown-linux-gnu aarch64-unknown-linux-gnu x86_64-pc-windows-msvc; do \
		rustup target add "$$target" || exit $$?; \
		cargo check --locked -p ipcprims-peer --features async --target "$$target" || exit $$?; \
	done

# Same goneat gap as ci-clippy; lint each non-host triple covered by check-targets.
clippy-targets: ## Lint async foundation crates on non-host CI targets
	@set -eu; \
	test -n "$(RUST_STABLE_VERSION)" || { echo "[!!] RUST_STABLE_VERSION is empty (check config/ci/pins.toml)"; exit 1; }; \
	if ! rustup run "$(RUST_STABLE_VERSION)" cargo --version >/dev/null 2>&1; then \
		rustup toolchain install "$(RUST_STABLE_VERSION)" --profile minimal --component clippy --no-self-update; \
	else \
		rustup component add --toolchain "$(RUST_STABLE_VERSION)" clippy >/dev/null 2>&1 || true; \
	fi; \
	host=$$(rustup run "$(RUST_STABLE_VERSION)" rustc -vV | sed -n 's/^host: //p'); \
	test -n "$$host"; \
	for target in x86_64-unknown-linux-gnu aarch64-unknown-linux-gnu x86_64-pc-windows-msvc; do \
		if [ "$$target" = "$$host" ]; then continue; fi; \
		rustup target add --toolchain "$(RUST_STABLE_VERSION)" "$$target"; \
		RUSTFLAGS="-Dwarnings" rustup run "$(RUST_STABLE_VERSION)" cargo clippy --locked \
			-p ipcprims-transport -p ipcprims-frame -p ipcprims-peer \
			--all-targets --features async --target "$$target" -- -D warnings; \
	done

prepush: check ci-clippy check-targets clippy-targets release-plan-check version-check version-tooling-test npm-publish-prereqs-check planning-hygiene surface-scan ## Run pre-push checks (thorough)
	@echo "[ok] Pre-push checks passed"

pr-final: prepush ## Final PR merge-readiness gate (requires LIMENSAFE_CATALOG_PATH and IPCPRIMS_SURFACE_PR_TEXT)
	@IPCPRIMS_SURFACE_SCAN_REQUIRED=1 PYTHON=$(PYTHON) ./scripts/surface-scan.sh
	@echo "[ok] PR final checks passed"

npm-publish-prereqs-check: ## Validate TypeScript npm trusted-publishing workflow prerequisites
	@bash scripts/check-npm-trusted-publish-runtime.sh

planning-hygiene: ## Verify no private planning-plane references exist in tracked files
	@bash scripts/check-planning-hygiene.sh

# -----------------------------------------------------------------------------
#CI/CD
# -----------------------------------------------------------------------------

ci: fmt-check lint test deny version-check ## Run local CI quality gates
	@echo "[ok] CI checks passed"

# -----------------------------------------------------------------------------
# Release Workflow
# -----------------------------------------------------------------------------
#
# Manual signing workflow (CI builds unsigned with read-only permissions; the
# maintainer verifies, signs, creates the draft and publishes locally):
#
# 1. CI uploads the unsigned payload as a workflow artifact on tag push
# 2. Fetch it: make release-download IPCPRIMS_RELEASE_RUN_ID=<run> IPCPRIMS_RELEASE_RUN_ATTEMPT=<n>
# 3. Stage tagged notes and anchors, then checksums: make release-stage
#    (release-notes, release-stage-anchors, release-checksums in order)
# 4. Sign checksums: make release-sign (requires IPCPRIMS_MINISIGN_KEY)
# 5. Export public keys: make release-export-keys
# 6. Verify everything: make release-verify
# 7. Create the draft with every asset (draft remains): make release-create-draft

DIST_RELEASE := dist/release
DIST_PUBLISHED := dist/published
DIST_LOCAL := dist/local

# The release tag is an explicit input (IPCPRIMS_RELEASE_TAG=vX.Y.Z). It is
# never derived from VERSION, git describe, or the branch. Every release target
# that reads the tag, directly or through a prerequisite or a script, lists
# release-require-tag as its first prerequisite, so a bare RELEASE_TAG from any
# origin (set or empty) or a missing IPCPRIMS_RELEASE_TAG fails before any other
# prerequisite or recipe runs. RELEASE_TAG_FREE_TARGETS names the release
# targets that read no tag; scripts/release-tag-controls.test.sh checks both
# lists against the recipes. Release targets run serially (.NOTPARALLEL).
RELEASE_TAG_ORIGIN := $(origin RELEASE_TAG)
ANCHORS_TRUST_ORIGIN := $(origin ANCHORS_TRUST_LOCAL_TAG)
RELEASE_TAG_FREE_TARGETS := release-clean release-tooling-test release-plan-check release-check \
	release-crates-list release-source-check release-export-pin release-validate-pin release-insert-anchors \
	release-verify-checksums release-verify-keys release-require-tag release-guard-provenance \
	release-pack-npm-redirector release-check-npm-trust

release-require-tag:
	@if [ "$(RELEASE_TAG_ORIGIN)" != "undefined" ]; then \
		echo "error: RELEASE_TAG is not accepted; set IPCPRIMS_RELEASE_TAG=vX.Y.Z"; exit 1; fi
	@if [ -z "$(IPCPRIMS_RELEASE_TAG)" ]; then \
		echo "error: IPCPRIMS_RELEASE_TAG=vX.Y.Z is required"; exit 1; fi

# Signing keys (operator environment). The minisign public pin is the committed
# docs/security/ipcprims-minisign.pub, read from the tagged commit; there is no
# environment override for it.
IPCPRIMS_MINISIGN_KEY ?=
IPCPRIMS_PGP_KEY_ID ?=
IPCPRIMS_GPG_HOMEDIR ?=

release-prepare-tag-message: release-require-tag ## Prepare the per-tag annotation messages (outside the repo)
	./scripts/release-tag-operator.sh prepare-message

release-tag: release-require-tag ## Create every release tag, signed and local only
	./scripts/release-tag-operator.sh local-tag

release-push-tag: release-require-tag ## Push the verified release tags atomically, then verify them
	./scripts/release-tag-operator.sh remote-push

release-verify-tag: release-require-tag ## Verify the local release tags against the committed pin
	./scripts/release-verify-tag.sh

release-verify-remote-tag: release-require-tag ## Verify the pushed release tags against the committed pin
	./scripts/release-verify-remote-tag.sh

release-export-pin: ## One time: write the public pins for review (refuses overwrite)
	./scripts/release-export-pin.sh

release-validate-pin: ## Validate the committed public pins and anchors
	./scripts/release-validate-pin.sh

release-insert-anchors: ## Derive the fingerprint anchors with decernor (refuses overwrite)
	./scripts/release-insert-anchors.sh

release-crates-list: ## List the published crates in registry order
	@$(PYTHON) -I -B scripts/release-crates.py list

release-source-check: ## Refuse build.rs, Cargo configuration, or path/git overrides in publishable crates
	@$(PYTHON) -I -B scripts/release-source-check.py HEAD

release-crates-dry-run: release-require-tag ## Per-crate cargo publish --dry-run from the detached release tag
	./scripts/release-crates-dry-run.sh

release-crates-publish: release-require-tag ## Maintainer-cued crates.io upload, one crate at a time
	@token_file="$${IPCPRIMS_CARGO_TOKEN_FILE:-}"; \
	if [ -z "$$token_file" ] || [ "$${token_file#/}" = "$$token_file" ] || [ ! -f "$$token_file" ] || [ -L "$$token_file" ] || [ ! -s "$$token_file" ] || ! grep -q '[^[:space:]]' "$$token_file"; then \
		echo "error: IPCPRIMS_CARGO_TOKEN_FILE must be an absolute path to an existing, non-empty regular file holding your crates.io token" >&2; \
		exit 1; \
	fi
	./scripts/release-crates-dry-run.sh --publish

release-github-preflight: release-require-tag ## Verify GitHub rulesets, immutable releases, and publish-npm environment
	./scripts/release-github-preflight.sh

release-check-npm-trust: ## Verify npm trusted publisher configuration across all 6 @3leaps/ipcprims* packages
	@node scripts/check-npm-trust.mjs

release-find-run: release-require-tag ## Print IPCPRIMS_RELEASE_RUN_ID and IPCPRIMS_RELEASE_RUN_ATTEMPT for IPCPRIMS_RELEASE_TAG
	./scripts/release-find-run.sh

release-tooling-test: ## Synthetic release-tooling controls (no operator keys)
	./scripts/release-tooling-test.sh

release-clean: ## Remove dist/release and dist/published contents
	@echo "Cleaning release directory..."
	rm -rf $(DIST_RELEASE) $(DIST_RELEASE).anchor $(DIST_PUBLISHED) $(DIST_PUBLISHED).anchor dist/published-npm dist/published-npm.anchor
	@echo "[ok] Release directory cleaned"

release-download: release-require-tag release-guard-tag-version-post release-guard-provenance ## Fetch the CI release payload (IPCPRIMS_RELEASE_RUN_ID, IPCPRIMS_RELEASE_RUN_ATTEMPT)
	./scripts/release-fetch-ci-artifacts.sh $(DIST_RELEASE)

release-stage-anchors: release-require-tag release-guard-tag-version-post ## Stage the fingerprint anchors from the tagged commit (before checksums)
	./scripts/release-stage-public.sh --anchors $(DIST_RELEASE)

release-fetch-anchors: release-require-tag ## Fetch a published release's verified anchors into ANCHORS_DIR
	@test -n "$(ANCHORS_DIR)" || { echo "error: ANCHORS_DIR=<new or empty directory> is required"; exit 1; }
	@case "$(ANCHORS_TRUST_ORIGIN)" in undefined|"command line") ;; *) \
		echo "error: ANCHORS_TRUST_LOCAL_TAG is accepted only on the make command line, for one run (make release-fetch-anchors ... ANCHORS_TRUST_LOCAL_TAG=1)"; exit 1;; esac
	env -u ANCHORS_TRUST_LOCAL_TAG IPCPRIMS_FETCH_TRUST_LOCAL="$(ANCHORS_TRUST_LOCAL_TAG)" \
		./scripts/release-fetch-anchors.sh "$(ANCHORS_DIR)"

release-stage: release-require-tag ## After release-download: copy notes, stage anchors, verify the payload, write checksums
	@$(MAKE) release-notes
	@$(MAKE) release-stage-anchors
	@$(MAKE) release-checksums

release-checksums: release-require-tag release-guard-downloaded ## Generate SHA256SUMS and SHA512SUMS
	./scripts/generate-checksums.sh $(DIST_RELEASE) $(IPCPRIMS_RELEASE_TAG)
	@$(MAKE) release-guard-checksummed --silent

release-sign: release-require-tag release-require-checksummed ## Sign checksum manifests (requires IPCPRIMS_MINISIGN_KEY)
	@if [ -z "$(IPCPRIMS_MINISIGN_KEY)" ]; then \
		echo "Error: IPCPRIMS_MINISIGN_KEY not set"; \
		echo ""; \
		echo "Set the path to your minisign secret key:"; \
		echo "  export IPCPRIMS_MINISIGN_KEY=/path/to/ipcprims.key"; \
		exit 1; \
	fi
	IPCPRIMS_MINISIGN_KEY=$(IPCPRIMS_MINISIGN_KEY) \
	IPCPRIMS_PGP_KEY_ID=$(IPCPRIMS_PGP_KEY_ID) \
	IPCPRIMS_GPG_HOMEDIR=$(IPCPRIMS_GPG_HOMEDIR) \
	./scripts/sign-release-assets.sh $(IPCPRIMS_RELEASE_TAG) $(DIST_RELEASE)

release-export-keys: release-require-tag release-require-checksummed release-guard-tag-version-post ## Stage committed public keys from the tagged commit
	./scripts/release-stage-public.sh $(DIST_RELEASE)

release-verify-checksums: ## Verify checksums match artifacts
	@echo "Verifying checksums..."
	cd $(DIST_RELEASE) && shasum -a 256 -c SHA256SUMS
	@echo "[ok] Checksums verified"

release-verify-signatures: release-require-tag ## Verify minisign/PGP signatures
	./scripts/verify-signatures.sh $(DIST_RELEASE)

release-verify-keys: ## Verify exported keys are public-only
	./scripts/verify-public-keys.sh $(DIST_RELEASE)

release-verify: release-require-tag release-guard-signed ## Run all release verification
	@echo "[ok] All release verifications passed"

release-check: version-check ## Version consistency + package check (does not publish)
	@echo "Checking release readiness..."
	@echo ""
	@echo "Packaging dependency root crate (does not cargo publish)..."
	$(CARGO) package -p ipcprims-transport --locked --no-verify
	@echo "[ok] Package check passed"

release-notes: release-require-tag ## Copy release notes to dist
	@src="docs/releases/$(IPCPRIMS_RELEASE_TAG).md"; \
	if [ -f "$$src" ]; then \
		cp "$$src" "$(DIST_RELEASE)/release-notes-$(IPCPRIMS_RELEASE_TAG).md" || exit 1; \
		echo "[ok] Copied release notes"; \
	else \
		echo "[!!] No release notes found at $$src"; \
		exit 1; \
	fi

release-create-draft: release-require-tag release-guard-tag-version-post release-guard-provenance release-guard-signed ## Create the draft release with every signed asset (never replaces)
	./scripts/release-create-draft.sh $(DIST_RELEASE)
	@$(MAKE) release-guard-uploaded --silent

release-publish: release-require-tag release-guard-tag-version-post release-guard-provenance ## Publish the verified draft release and require .immutable == true
	@node scripts/release-integrity.mjs publish --dir $(DIST_RELEASE)

release-publish-registries: release-require-tag release-guard-tag-version-post ## Dispatch registry-publish.yml after verifying immutable release (DRY_RUN=true|false, REGISTRY=all|npm)
	./scripts/release-publish-registries.sh

release-registry-status: release-require-tag ## Check published version visibility across crates.io and all 6 npm packages
	@$(PYTHON) -I -B scripts/release-registry-status.py --tag "$(IPCPRIMS_RELEASE_TAG)"

release-stage-published: release-require-tag release-guard-tag-version-post ## Download and verify the published GitHub release into dist/published
	rm -rf $(DIST_PUBLISHED) $(DIST_PUBLISHED).anchor
	./scripts/release-stage-published.sh $(DIST_PUBLISHED)

release-stage-published-npm: release-require-tag release-guard-tag-version-post ## Download, verify, and stage only npm tarballs into dist/published-npm
	rm -rf dist/published-npm dist/published-npm.anchor
	./scripts/release-stage-published.sh --npm-only

release-verify-registries: release-require-tag release-guard-tag-version-post ## Verify crates.io, Go module proxy, and npm (with SLSA provenance) serve the exact release
	@node scripts/release-integrity.mjs verify-registries --dir $(DIST_PUBLISHED)

release-pack-npm-redirector: ## Build the bare-name npm redirector tarball (ipcprims-<version>.tgz)
	./scripts/pack-npm-redirector.sh dist/npm-redirector "$(VERSION)"

release-preflight: release-require-tag release-plan-check version-check ## Verify all pre-tag requirements (REQUIRED before tagging)
	@echo "Running release preflight checks..."
	@echo ""
	@# Check 0: the pinned YAML reader the workflow checkers need (config/yamlprims-cli.txt)
	@$(PYTHON) -I -B scripts/yaml_json.py identify >/dev/null && echo "[ok] YAML reader $$IPCPRIMS_YAMLPRIMS_BIN"
	@$(MAKE) workflow-pin --silent
	@echo "[ok] Workflow pins and permissions verified"
	@# Check 1: Working tree must be clean
	@if [ -n "$$(git status --porcelain 2>/dev/null)" ]; then \
		echo "[!!] Working tree not clean - commit or stash changes first"; \
		git status --short; \
		exit 1; \
	fi
	@echo "[ok] Working tree is clean"
	@# Check 2: Explicit intended tag and complete authored version pack
	@$(MAKE) release-guard-tag-version MODE=pre-tag --silent
	@$(MAKE) release-guard-provenance --silent
	@# Check 3: Prepush quality gates
	@$(MAKE) prepush --silent
	@echo "[ok] Prepush checks passed"
	@# Check 4: Required release-scope public-surface scan (tree and every commit message)
	@IPCPRIMS_SURFACE_SCAN_REQUIRED=1 IPCPRIMS_SURFACE_SCOPE=release PYTHON=$(PYTHON) ./scripts/surface-scan.sh
	@# Check 5: Release notes and local/remote sync
	@version_file=$$(cat $(VERSION_FILE)); \
	release_notes="docs/releases/v$$version_file.md"; \
	if [ ! -f "$$release_notes" ]; then \
		echo "[!!] Release notes not found at $$release_notes"; \
		exit 1; \
	fi; \
	echo "[ok] Release notes exist: $$release_notes"; \
	echo "[..] Verifying local/remote sync..."; \
	git fetch origin >/dev/null 2>&1; \
	local_only=$$(git log --oneline origin/main..HEAD 2>/dev/null | wc -l | tr -d ' '); \
	remote_only=$$(git log --oneline HEAD..origin/main 2>/dev/null | wc -l | tr -d ' '); \
	if [ "$$local_only" -gt 0 ] || [ "$$remote_only" -gt 0 ]; then \
		echo "[!!] Local and remote are out of sync"; \
		if [ "$$local_only" -gt 0 ]; then \
			echo "    $$local_only local commit(s) not pushed"; \
		fi; \
		if [ "$$remote_only" -gt 0 ]; then \
			echo "    $$remote_only remote commit(s) not pulled"; \
		fi; \
		exit 1; \
	fi; \
	echo "[ok] Local and remote are in sync"; \
	echo ""; \
	echo "[ok] All preflight checks passed - ready to tag"; \
	echo "    Next: make release-prepare-tag-message, then make release-tag (every tag in the set, signed)"

release: release-require-tag ## Fetch, sign and create the draft release; it remains unpublished
	@$(MAKE) release-clean
	@$(MAKE) release-download
	@$(MAKE) release-stage
	@$(MAKE) release-sign
	@$(MAKE) release-export-keys
	@$(MAKE) release-verify
	@$(MAKE) release-create-draft
	@echo "[ok] Release $(IPCPRIMS_RELEASE_TAG) draft created; it remains unpublished"

# -----------------------------------------------------------------------------
# Version Management
# -----------------------------------------------------------------------------

VERSION_FILE := VERSION

version: ## Print current version
	@echo "$(VERSION)"

version-patch: ## Bump patch version (0.1.0 -> 0.1.1)
	@node scripts/version-pack.mjs bump patch

version-minor: ## Bump minor version (0.1.0 -> 0.2.0)
	@node scripts/version-pack.mjs bump minor

version-major: ## Bump major version (0.1.0 -> 1.0.0)
	@node scripts/version-pack.mjs bump major

version-set: ## Set explicit version (V=X.Y.Z)
	@if [ -z "$(V)" ]; then \
		echo "Usage: make version-set V=1.2.3"; \
		exit 1; \
	fi
	@node scripts/version-pack.mjs set "$(V)"

version-sync: ## Sync VERSION to every authored Rust/TypeScript coordinate
	@node scripts/version-pack.mjs sync

version-check: ## Validate the complete authored version pack
	@node scripts/version-pack.mjs check

release-plan-check: ## Validate the machine-readable release surface plan
	@node scripts/version-pack.mjs plan-check

version-tooling-test: ## Run isolated version, integrity, npm-release, and platform-package controls
	@node --test scripts/version-pack.test.mjs scripts/release-integrity.test.mjs scripts/npm-release.test.mjs scripts/check-npm-trust.test.mjs bindings/typescript/scripts/platform-packages.test.mjs

MODE ?= pre-tag
release-guard-tag-version: release-require-tag ## Validate the explicit release tag against VERSION
	@IPCPRIMS_TAG_GUARD_MODE="$(MODE)" \
		IPCPRIMS_RELEASE_TAG="$(IPCPRIMS_RELEASE_TAG)" \
		bash scripts/release-guard-tag-version.sh

release-guard-tag-version-post: release-require-tag ## Require exact annotated canonical/Go tags on HEAD
	@IPCPRIMS_TAG_GUARD_MODE=post-tag \
		IPCPRIMS_RELEASE_TAG="$(IPCPRIMS_RELEASE_TAG)" \
		bash scripts/release-guard-tag-version.sh

release-guard-provenance: ## Require attribution and bind stored tag messages when tags exist
	@node scripts/release-integrity.mjs provenance

release-guard-downloaded: release-require-tag ## Verify the exact downloaded draft payload inventory
	@node scripts/release-integrity.mjs downloaded --dir $(DIST_RELEASE)

release-guard-checksummed: release-require-tag ## Verify both checksum manifests cover the exact payload
	@node scripts/release-integrity.mjs checksummed --dir $(DIST_RELEASE)

release-require-checksummed: release-require-tag ## Internal prerequisite allowing known later-phase files during recovery
	@node scripts/release-integrity.mjs require-checksummed --dir $(DIST_RELEASE)

release-guard-signed: release-require-tag ## Verify exact signatures, public keys, and any prior remote assets
	@node scripts/release-integrity.mjs signed --dir $(DIST_RELEASE)

release-guard-uploaded: release-require-tag ## Verify a fresh copy of the complete remote draft
	@node scripts/release-integrity.mjs uploaded --dir $(DIST_RELEASE)

release-guard-remote: release-require-tag release-guard-tag-version-post ## Verify staged published release and native runtime smoke after publish
	@node scripts/release-integrity.mjs remote --dir $(DIST_PUBLISHED)
