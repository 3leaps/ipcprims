# ipcprims Makefile
# GPL-free, cross-platform IPC primitives library
#
# Quick Reference:
#   make help       - Show all available targets
#   make bootstrap  - Install tools (sfetch -> goneat)
#   make check      - Run all quality checks (fmt, lint, test, deny)
#   make fmt        - Format code (cargo fmt)
#   make build      - Build all crates

.PHONY: all help bootstrap bootstrap-rust-tools bootstrap-force tools goneat-version check check-all test fmt fmt-check lint build clean version install dogfood-cli
.PHONY: doctor-env
.PHONY: check-windows check-windows-msvc check-windows-gnu check-windows-arm64-msvc
.PHONY: clippy-targets check-unix-clippy
.PHONY: ffi-header build-ffi go-bindings-sync go-build go-test ts-build ts-test
.PHONY: precommit prepush ci-clippy check-targets npm-publish-prereqs-check planning-hygiene ci-pins-sync ci-pins-check deny audit
.PHONY: msrv
.PHONY: build-release
.PHONY: version-patch version-minor version-major version-set version-sync version-check
.PHONY: ci release-check release-preflight
.PHONY: release-guard-tag-version
.PHONY: release-clean release-download release-checksums release-sign release-export-keys
.PHONY: release-verify release-verify-checksums release-verify-signatures release-verify-keys
.PHONY: release-notes release-upload release

# -----------------------------------------------------------------------------
# Configuration
# -----------------------------------------------------------------------------

VERSION := $(shell cargo metadata --format-version 1 2>/dev/null | \
	grep -o '"version":"[^"]*"' | head -1 | cut -d'"' -f4 || echo "dev")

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
	@echo "  release-guard-tag-version  Verify tag matches VERSION file"
	@echo "  release-check      Version consistency + package check"
	@echo "  release-clean      Remove dist/release contents"
	@echo "  release-download   Download release assets from GitHub"
	@echo "  release-checksums  Generate SHA256SUMS and SHA512SUMS"
	@echo "  release-sign       Sign checksum manifests (minisign + PGP)"
	@echo "  release-export-keys Export public signing keys"
	@echo "  release-verify     Verify checksums, signatures, and keys"
	@echo "  release-notes      Copy release notes to dist"
	@echo "  release-upload     Upload signed artifacts to GitHub"
	@echo "  release            Full signing workflow (clean -> upload)"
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

check: fmt-check lint test deny ## Run all quality checks
	@echo "[ok] All quality checks passed"

check-all: check version-check npm-publish-prereqs-check planning-hygiene ## Run all quality and hygiene checks
	@echo "[ok] All repository checks passed"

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
	@./scripts/check-npm-publish-prereqs.sh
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
	@cd $(TS_BINDINGS_DIR) && npm install && npm run build:native
	@echo "[ok] TypeScript bindings build complete"

ts-test: ## Run TypeScript bindings tests
	@echo "Running TypeScript bindings tests..."
	@cd $(TS_BINDINGS_DIR) && npm install && npm test && npm run typecheck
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

prepush: check ci-clippy check-targets clippy-targets version-check npm-publish-prereqs-check planning-hygiene ## Run pre-push checks (thorough)
	@echo "[ok] Pre-push checks passed"

npm-publish-prereqs-check: ## Validate TypeScript npm trusted-publishing workflow prerequisites
	@./scripts/check-npm-publish-prereqs.sh

planning-hygiene: ## Verify no private planning-plane references exist in tracked files
	@bash scripts/check-planning-hygiene.sh

# -----------------------------------------------------------------------------
# Version Management
# -----------------------------------------------------------------------------

VERSION_FILE := VERSION

version: ## Print current version
	@echo "$(VERSION)"

version-patch: ## Bump patch version (0.1.0 -> 0.1.1)
	@current=$$(cat $(VERSION_FILE)); \
	major=$$(echo $$current | cut -d. -f1); \
	minor=$$(echo $$current | cut -d. -f2); \
	patch=$$(echo $$current | cut -d. -f3); \
	new_patch=$$((patch + 1)); \
	new_version="$$major.$$minor.$$new_patch"; \
	echo "$$new_version" > $(VERSION_FILE); \
	echo "Version bumped: $$current -> $$new_version"

version-minor: ## Bump minor version (0.1.0 -> 0.2.0)
	@current=$$(cat $(VERSION_FILE)); \
	major=$$(echo $$current | cut -d. -f1); \
	minor=$$(echo $$current | cut -d. -f2); \
	new_minor=$$((minor + 1)); \
	new_version="$$major.$$new_minor.0"; \
	echo "$$new_version" > $(VERSION_FILE); \
	echo "Version bumped: $$current -> $$new_version"

version-major: ## Bump major version (0.1.0 -> 1.0.0)
	@current=$$(cat $(VERSION_FILE)); \
	major=$$(echo $$current | cut -d. -f1); \
	new_major=$$((major + 1)); \
	new_version="$$new_major.0.0"; \
	echo "$$new_version" > $(VERSION_FILE); \
	echo "Version bumped: $$current -> $$new_version"

version-set: ## Set explicit version (V=X.Y.Z)
	@if [ -z "$(V)" ]; then \
		echo "Usage: make version-set V=1.2.3"; \
		exit 1; \
	fi
	@echo "$(V)" > $(VERSION_FILE)
	@echo "Version set to $(V)"

version-sync: ## Sync VERSION file to Cargo.toml and TypeScript package manifests
	@ver=$$(cat $(VERSION_FILE)); \
	if command -v cargo-set-version >/dev/null 2>&1; then \
		cargo set-version --workspace "$$ver"; \
		echo "[ok] Synced Cargo.toml to $$ver"; \
	else \
		echo "[!!] cargo-edit not installed (cargo install cargo-edit --version $(CARGO_EDIT_VERSION) --locked)"; \
		echo "Manual update required: set version = \"$$ver\" in Cargo.toml"; \
	fi
	@ver=$$(cat $(VERSION_FILE)); \
	ts_root="bindings/typescript"; \
	if [ -f "$$ts_root/package.json" ]; then \
		sed -i.bak 's/"version": "[^"]*"/"version": "'"$$ver"'"/' "$$ts_root/package.json"; \
		sed -i.bak 's/\("@3leaps\/ipcprims-[^"]*": \)"[^"]*"/\1"'"$$ver"'"/' "$$ts_root/package.json"; \
		rm -f "$$ts_root/package.json.bak"; \
		echo "[ok] Synced $$ts_root/package.json to $$ver"; \
		for pkg in "$$ts_root"/npm/*/package.json; do \
			if [ -f "$$pkg" ]; then \
				sed -i.bak 's/"version": "[^"]*"/"version": "'"$$ver"'"/' "$$pkg"; \
				rm -f "$$pkg.bak"; \
			fi; \
		done; \
		echo "[ok] Synced $$ts_root/npm/*/package.json to $$ver"; \
		if [ -f "$$ts_root/package-lock.json" ]; then \
			(cd "$$ts_root" && npm install --package-lock-only --ignore-scripts); \
			echo "[ok] Synced $$ts_root/package-lock.json to $$ver"; \
		fi; \
	fi

version-check: ## Validate version consistency across files
	@echo "Checking version consistency..."
	@./scripts/check-version.sh

# -----------------------------------------------------------------------------
# CI/CD
# -----------------------------------------------------------------------------

ci: fmt-check lint test deny version-check ## Run exactly what CI runs
	@echo "[ok] CI checks passed"

release-check: version-check ## Version consistency + package check
	@echo "Checking release readiness..."
	@echo ""
	@echo "Packaging all workspace crates..."
	@$(CARGO) package --workspace
	@echo "[ok] All crates package successfully"
	@echo ""
	@echo "Release checklist:"
	@echo "  ✓ Version consistency validated"
	@echo "  ✓ All crates pass package check"
	@echo ""
	@echo "Next steps:"
	@echo "  1. make release-preflight"
	@echo "  2. git tag v$$(cat $(VERSION_FILE))"
	@echo "  3. git push origin v$$(cat $(VERSION_FILE))"
	@echo "  4. Wait for CI + release workflow"
	@echo "  5. make release (sign + upload)"

# -----------------------------------------------------------------------------
# Release Signing
# -----------------------------------------------------------------------------
#
# Workflow:
# 1. Pre-tag: make release-preflight
# 2. Tag and push: git tag vX.Y.Z && git push origin vX.Y.Z
# 3. Wait for GitHub Actions release workflow to create draft release
# 4. Sign locally: make release (or individual steps below)
#
# Environment variables (source ~/devsecops/vars/3leaps-ipcprims-cicd.sh):
#   IPCPRIMS_MINISIGN_KEY  - Path to minisign secret key (required)
#   IPCPRIMS_MINISIGN_PUB  - Path to minisign public key (optional, derived from KEY)
#   IPCPRIMS_PGP_KEY_ID    - PGP key ID for GPG signing (optional)
#   IPCPRIMS_GPG_HOMEDIR   - Custom GPG home directory (optional)
#
# --- Bindings release workflow ---
# Go bindings:
#   Before tagging, run go-bindings.yml workflow (manual dispatch).
#   Workflow builds FFI for all platforms and creates PR with prebuilt libs.
#   Merge the PR, then tag the merge commit.
#
# TypeScript bindings:
#   After tagging and signing, run typescript-napi-prebuilds.yml on the tag.
#   Then run typescript-publish-npm.yml with OIDC trusted publishing.

DIST_RELEASE := dist/release
IPCPRIMS_RELEASE_TAG ?= $(shell git describe --tags --abbrev=0 2>/dev/null || echo v$(VERSION))

# Signing keys (set via environment or vars file)
IPCPRIMS_MINISIGN_KEY ?=
IPCPRIMS_MINISIGN_PUB ?=
IPCPRIMS_PGP_KEY_ID ?=
IPCPRIMS_GPG_HOMEDIR ?=

release-preflight: ## Verify all pre-tag requirements (REQUIRED before tagging)
	@echo "Running release preflight checks..."
	@echo ""
	@# Check 1: Working tree must be clean
	@if [ -n "$$(git status --porcelain 2>/dev/null)" ]; then \
		echo "[!!] Working tree not clean - commit or stash changes first"; \
		git status --short; \
		exit 1; \
	fi
	@echo "[ok] Working tree is clean"
	@# Check 2: Prepush quality gates
	@$(MAKE) prepush --silent
	@echo "[ok] Prepush checks passed"
	@# Check 3: Version sync (full check: VERSION, Cargo.toml, TypeScript packages)
	@$(MAKE) version-check --silent
	@echo "[ok] Version synced"
	@# Check 4: Release notes exist
	@version_file=$$(cat $(VERSION_FILE) 2>/dev/null); \
	release_notes="docs/releases/v$$version_file.md"; \
	if [ ! -f "$$release_notes" ]; then \
		echo "[!!] Release notes not found at $$release_notes"; \
		exit 1; \
	fi
	@echo "[ok] Release notes exist"
	@# Check 5: Local/remote sync
	@echo "[..] Verifying local/remote sync..."; \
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
	fi
	@echo "[ok] Local and remote are in sync"
	@echo ""
	@echo "[ok] All preflight checks passed - ready to tag"
	@version_file=$$(cat $(VERSION_FILE) 2>/dev/null); \
	echo "    Next: git tag \"v$$version_file\" -m \"Release $$version_file\""

release-guard-tag-version: ## Verify tag matches VERSION file
	./scripts/release-guard-tag-version.sh

release-clean: ## Remove dist/release contents
	@echo "Cleaning release directory..."
	rm -rf $(DIST_RELEASE)
	@echo "[ok] Release directory cleaned"

release-download: ## Download release assets from GitHub
	@if [ -z "$(IPCPRIMS_RELEASE_TAG)" ] || [ "$(IPCPRIMS_RELEASE_TAG)" = "v" ]; then \
		echo "Error: No release tag found. Set IPCPRIMS_RELEASE_TAG=vX.Y.Z"; \
		exit 1; \
	fi
	./scripts/download-release-assets.sh $(IPCPRIMS_RELEASE_TAG) $(DIST_RELEASE)

release-checksums: ## Generate SHA256SUMS and SHA512SUMS
	./scripts/generate-checksums.sh $(DIST_RELEASE)

release-sign: ## Sign checksum manifests (requires IPCPRIMS_MINISIGN_KEY)
	@if [ -z "$(IPCPRIMS_MINISIGN_KEY)" ]; then \
		echo "Error: IPCPRIMS_MINISIGN_KEY not set"; \
		echo ""; \
		echo "Source the vars file:"; \
		echo "  source ~/devsecops/vars/3leaps-ipcprims-cicd.sh"; \
		exit 1; \
	fi
	IPCPRIMS_MINISIGN_KEY=$(IPCPRIMS_MINISIGN_KEY) \
	IPCPRIMS_PGP_KEY_ID=$(IPCPRIMS_PGP_KEY_ID) \
	IPCPRIMS_GPG_HOMEDIR=$(IPCPRIMS_GPG_HOMEDIR) \
	./scripts/sign-release-assets.sh $(IPCPRIMS_RELEASE_TAG) $(DIST_RELEASE)

release-export-keys: ## Export public signing keys
	IPCPRIMS_MINISIGN_KEY=$(IPCPRIMS_MINISIGN_KEY) \
	IPCPRIMS_MINISIGN_PUB=$(IPCPRIMS_MINISIGN_PUB) \
	IPCPRIMS_PGP_KEY_ID=$(IPCPRIMS_PGP_KEY_ID) \
	IPCPRIMS_GPG_HOMEDIR=$(IPCPRIMS_GPG_HOMEDIR) \
	./scripts/export-release-keys.sh $(DIST_RELEASE)

release-verify-checksums: ## Verify checksums match artifacts
	@echo "Verifying checksums..."
	cd $(DIST_RELEASE) && shasum -a 256 -c SHA256SUMS
	@echo "[ok] Checksums verified"

release-verify-signatures: ## Verify minisign/PGP signatures
	./scripts/verify-signatures.sh $(DIST_RELEASE)

release-verify-keys: ## Verify exported keys are public-only
	./scripts/verify-public-keys.sh $(DIST_RELEASE)

release-verify: release-verify-checksums release-verify-signatures release-verify-keys ## Run all release verification
	@echo "[ok] All release verifications passed"

release-notes: ## Copy release notes to dist
	@src="docs/releases/$(IPCPRIMS_RELEASE_TAG).md"; \
	if [ -f "$$src" ]; then \
		cp "$$src" "$(DIST_RELEASE)/release-notes-$(IPCPRIMS_RELEASE_TAG).md"; \
		echo "[ok] Copied release notes"; \
	else \
		echo "[--] No release notes found at $$src"; \
	fi

release-upload: release-verify release-notes ## Upload signed artifacts to GitHub release
	./scripts/upload-release-assets.sh $(IPCPRIMS_RELEASE_TAG) $(DIST_RELEASE)

release: release-guard-tag-version release-clean release-download release-checksums release-sign release-export-keys release-upload ## Full signing workflow (after CI build)
	@echo "[ok] Release $(IPCPRIMS_RELEASE_TAG) complete"
