#!/usr/bin/env bash
# Strip embedded LLVM/GCC LTO bitcode sections from Rust staticlib (.a) archives
# and verify fail-closed that zero prohibited LTO sections or segments remain.
#
# Rust distributes precompiled libstd/libcore .rlib objects with embedded LLVM
# bitcode sections (.llvmbc/.llvmcmd on ELF/COFF; __LLVM,__bitcode/__cmdline on
# Mach-O) and copies those .o members verbatim into staticlib archives. Go 1.27+
# cgo security validation rejects any static archive in #cgo LDFLAGS containing
# LTO bitcode sections or segments (.llvmbc, .llvmcmd, .llvm.lto*, .gnu.lto_*,
# .gnu.debuglto_*, ELF SHT_LLVM_LTO 0x6fff4c0c, Mach-O __LLVM / __GNU_LTO).
set -euo pipefail

if [ "$#" -lt 1 ]; then
	echo "usage: $0 <archive.a> [<archive.a> ...]" >&2
	exit 2
fi

RUSTC_SYSROOT=""
if command -v rustc >/dev/null 2>&1; then
	RUSTC_SYSROOT="$(rustc --print sysroot 2>/dev/null || true)"
fi

find_objcopy() {
	if command -v llvm-objcopy >/dev/null 2>&1; then
		command -v llvm-objcopy
		return 0
	fi
	if [ -n "$RUSTC_SYSROOT" ] && [ -d "$RUSTC_SYSROOT/lib/rustlib" ]; then
		local name found
		for name in llvm-objcopy llvm-objcopy.exe rust-objcopy rust-objcopy.exe; do
			found="$(find "$RUSTC_SYSROOT/lib/rustlib" -maxdepth 3 -name "$name" 2>/dev/null | head -n 1 || true)"
			if [ -n "$found" ] && [ -x "$found" ]; then
				printf '%s\n' "$found"
				return 0
			fi
		done
	fi
	if command -v objcopy >/dev/null 2>&1; then
		command -v objcopy
		return 0
	fi
	return 1
}

OBJCOPY_BIN="$(find_objcopy || true)"
if [ -z "$OBJCOPY_BIN" ]; then
	echo "error: llvm-objcopy/rust-objcopy (run: rustup component add llvm-tools) or objcopy is required to strip LTO bitcode from static archives" >&2
	exit 1
fi

PYTHON_BIN=""
if command -v python3 >/dev/null 2>&1; then
	PYTHON_BIN="$(command -v python3)"
elif command -v python >/dev/null 2>&1; then
	PYTHON_BIN="$(command -v python)"
else
	echo "error: python3 is required to verify stripped static archives" >&2
	exit 1
fi

WORK_TMPDIR="$(mktemp -d)"
cleanup_tmpdir() {
	rm -rf "$WORK_TMPDIR"
}
trap cleanup_tmpdir EXIT INT TERM HUP

run_objcopy() {
	local stderr_file="$WORK_TMPDIR/objcopy.stderr" rc=0
	: >"$stderr_file"
	if [ -n "$RUSTC_SYSROOT" ] && [ -d "$RUSTC_SYSROOT/lib" ]; then
		# Avoid empty path elements (`:` at end when unset) which add CWD to Linux ld.so search.
		PATH="$RUSTC_SYSROOT/bin:$RUSTC_SYSROOT/lib${PATH:+:$PATH}" \
			LD_LIBRARY_PATH="$RUSTC_SYSROOT/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
			DYLD_FALLBACK_LIBRARY_PATH="$RUSTC_SYSROOT/lib${DYLD_FALLBACK_LIBRARY_PATH:+:$DYLD_FALLBACK_LIBRARY_PATH}" \
			"$OBJCOPY_BIN" "$@" 2>"$stderr_file" || rc=$?
	else
		"$OBJCOPY_BIN" "$@" 2>"$stderr_file" || rc=$?
	fi
	if [ -s "$stderr_file" ]; then
		cat "$stderr_file" >&2
	fi
	if [ "$rc" -ne 0 ] || grep -qiE 'unable to recognise the format|file format not recognized' "$stderr_file"; then
		echo "error: $OBJCOPY_BIN failed to process target archive format (use llvm-objcopy or rust-objcopy for cross-arch archives)" >&2
		return 1
	fi
}

verify_no_lto_sections() {
	# Run Python in isolated mode (-I -B) so checkout-local modules or PYTHONPATH cannot shadow stdlib imports.
	"$PYTHON_BIN" -I -B - "$@" <<'PY'
import os
import sys

sys.path[:] = [
    p
    for p in sys.path
    if p not in ("", ".") and os.path.realpath(p) != os.path.realpath(os.getcwd())
]

import struct  # noqa: E402

# Microsoft ANON_OBJECT_HEADER_BIGOBJ CLSID {D1BAA1C7-BAEE-4ba9-AF20-FAF66AA4DCB8} in mixed-endian GUID layout:
BIGOBJ_CLSID = bytes.fromhex("c7a1bad1eebaa94baf20faf66aa4dcb8")
COFF_MACHINES = {0x8664, 0xAA64, 0x014C, 0x01C4}
MACHO_MAGICS = {0xFEEDFACF, 0xCFFAEDFE, 0xFEEDFACE, 0xCEFAEDFE}
BSD_SYMDEF_NAMES = {
    "__.SYMDEF",
    "__.SYMDEF SORTED",
    "__.SYMDEF_64",
    "__.SYMDEF_64 SORTED",
}
ELF_DISALLOWED_SHT = {
    0x6FFF4C0C: "SHT_LLVM_LTO",
    0x6FFF4C01: "SHT_LLVM_LINKER_OPTIONS",
    0x6FFF4C04: "SHT_LLVM_DEPENDENT_LIBRARIES",
}


def is_disallowed_section(name: str, seg: str = "") -> bool:
    if seg in ("__LLVM", "__GNU_LTO"):
        return True
    if name in (".llvmbc", ".llvmcmd"):
        return True
    if name.startswith((".llvm.lto", ".gnu.lto_", ".gnu.debuglto_")):
        return True
    return False


def check_elf(buf: bytes) -> list[str]:
    if len(buf) < 52:
        raise ValueError("truncated ELF header")
    ei_class = buf[4]
    ei_data = buf[5]
    if ei_data == 1:
        endian = "<"
    elif ei_data == 2:
        endian = ">"
    else:
        raise ValueError(f"invalid ELF data encoding {ei_data}")

    if ei_class == 2:
        if len(buf) < 64:
            raise ValueError("truncated ELF64 header")
        e_shoff = struct.unpack_from(endian + "Q", buf, 40)[0]
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(endian + "HHH", buf, 58)
        min_shent, off_offset, size_offset, link_offset, fmt = 64, 24, 32, 40, "Q"
    elif ei_class == 1:
        e_shoff = struct.unpack_from(endian + "I", buf, 32)[0]
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(endian + "HHH", buf, 46)
        min_shent, off_offset, size_offset, link_offset, fmt = 40, 16, 20, 24, "I"
    else:
        raise ValueError(f"invalid ELF class {ei_class}")

    if e_shoff == 0:
        raise ValueError("ELF object missing section header table (e_shoff == 0)")
    if e_shentsize < min_shent:
        raise ValueError(f"invalid ELF e_shentsize {e_shentsize} < {min_shent}")
    if e_shoff + e_shentsize > len(buf):
        raise ValueError("ELF section header 0 out of bounds")

    if e_shnum == 0:
        e_shnum = struct.unpack_from(endian + fmt, buf, e_shoff + size_offset)[0]
        if e_shnum == 0:
            raise ValueError("ELF extended section count in shdr[0].sh_size is zero")
    if e_shstrndx == 0xFFFF:
        e_shstrndx = struct.unpack_from(endian + "I", buf, e_shoff + link_offset)[0]

    if e_shoff + e_shnum * e_shentsize > len(buf):
        raise ValueError("ELF section header table exceeds member size")
    if e_shstrndx == 0 or e_shstrndx >= e_shnum:
        raise ValueError(f"invalid ELF e_shstrndx {e_shstrndx} (e_shnum={e_shnum})")

    str_hdr = e_shoff + e_shstrndx * e_shentsize
    str_off = struct.unpack_from(endian + fmt, buf, str_hdr + off_offset)[0]
    str_sz = struct.unpack_from(endian + fmt, buf, str_hdr + size_offset)[0]
    if str_off + str_sz > len(buf):
        raise ValueError("ELF shstrtab exceeds member size")
    strtab = buf[str_off : str_off + str_sz]

    bad: list[str] = []
    for i in range(e_shnum):
        sh = e_shoff + i * e_shentsize
        sh_name, sh_type = struct.unpack_from(endian + "II", buf, sh)
        if sh_name >= len(strtab):
            raise ValueError(f"ELF section {i} sh_name {sh_name} exceeds shstrtab")
        end = strtab.find(b"\x00", sh_name)
        if end == -1:
            raise ValueError(f"unterminated ELF section name at shstrtab+{sh_name}")
        sname = strtab[sh_name:end].decode("latin1")
        if sh_type in ELF_DISALLOWED_SHT:
            bad.append(f"{sname or '<unnamed>'}({ELF_DISALLOWED_SHT[sh_type]})")
        elif is_disallowed_section(sname):
            bad.append(sname)
    return bad


def check_macho(buf: bytes) -> list[str]:
    if len(buf) < 28:
        raise ValueError("truncated Mach-O header")
    magic = struct.unpack_from("<I", buf, 0)[0]
    if magic == 0xFEEDFACF:
        endian, is64, hdr_sz = "<", True, 32
    elif magic == 0xCFFAEDFE:
        endian, is64, hdr_sz = ">", True, 32
    elif magic == 0xFEEDFACE:
        endian, is64, hdr_sz = "<", False, 28
    elif magic == 0xCEFAEDFE:
        endian, is64, hdr_sz = ">", False, 28
    else:
        raise ValueError(f"unsupported Mach-O magic 0x{magic:08x}")

    if len(buf) < hdr_sz:
        raise ValueError("truncated Mach-O header")
    ncmds, sizeofcmds = struct.unpack_from(endian + "II", buf, 16)
    if hdr_sz + sizeofcmds > len(buf):
        raise ValueError("Mach-O load commands exceed member size")

    pos = hdr_sz
    bad: list[str] = []
    for _ in range(ncmds):
        if pos + 8 > hdr_sz + sizeofcmds:
            raise ValueError("truncated Mach-O load command header")
        cmd, cmdsize = struct.unpack_from(endian + "II", buf, pos)
        if cmdsize < 8 or pos + cmdsize > hdr_sz + sizeofcmds:
            raise ValueError("invalid Mach-O load command size")
        if cmd in (0x19, 0x01):  # LC_SEGMENT_64 or LC_SEGMENT
            cmd_is64 = cmd == 0x19
            if cmd_is64 != is64:
                raise ValueError("mismatched Mach-O segment load command width")
            seg_hdr_sz = 72 if is64 else 56
            sect_sz = 80 if is64 else 68
            nsects_off = pos + (64 if is64 else 48)
            if cmdsize < seg_hdr_sz:
                raise ValueError("truncated Mach-O segment command")
            cmd_segname = buf[pos + 8 : pos + 24].split(b"\x00", 1)[0].decode("latin1")
            if cmd_segname in ("__LLVM", "__GNU_LTO"):
                bad.append(f"segment:{cmd_segname}")
            nsects = struct.unpack_from(endian + "I", buf, nsects_off)[0]
            if seg_hdr_sz + nsects * sect_sz > cmdsize:
                raise ValueError("Mach-O section headers exceed segment command size")
            sect_pos = pos + seg_hdr_sz
            for s in range(nsects):
                sp = sect_pos + s * sect_sz
                sectname = buf[sp : sp + 16].split(b"\x00", 1)[0].decode("latin1")
                segname = buf[sp + 16 : sp + 32].split(b"\x00", 1)[0].decode("latin1")
                if is_disallowed_section(sectname, segname):
                    bad.append(f"{segname},{sectname}")
        pos += cmdsize
    if pos != hdr_sz + sizeofcmds:
        raise ValueError("Mach-O load command bytes did not match sizeofcmds")
    return bad


def _check_coff_sections(
    buf: bytes,
    sect_off: int,
    nsects: int,
    symptr: int,
    nsyms: int,
    sym_entry_sz: int,
) -> list[str]:
    if nsects == 0:
        raise ValueError("COFF object has zero sections")
    if sect_off + nsects * 40 > len(buf):
        raise ValueError("COFF section table exceeds member size")
    strtab = b""
    if symptr != 0 or nsyms != 0:
        if symptr == 0:
            raise ValueError("COFF nsyms > 0 with symptr == 0")
        st_off = symptr + nsyms * sym_entry_sz
        if st_off + 4 > len(buf):
            raise ValueError("COFF string table header exceeds member size")
        st_sz = struct.unpack_from("<I", buf, st_off)[0]
        if st_sz < 4 or st_off + st_sz > len(buf):
            raise ValueError("COFF string table exceeds member size")
        strtab = buf[st_off : st_off + st_sz]

    bad: list[str] = []
    for i in range(nsects):
        raw = buf[sect_off + i * 40 : sect_off + i * 40 + 8]
        name = raw.split(b"\x00", 1)[0].decode("latin1")
        if name.startswith("/"):
            if not name[1:].isdigit():
                raise ValueError(f"invalid COFF indirect section name {name!r}")
            off = int(name[1:])
            if off < 4 or off >= len(strtab):
                raise ValueError(f"COFF section name offset /{off} out of string table bounds")
            end = strtab.find(b"\x00", off)
            if end == -1:
                raise ValueError(f"unterminated COFF long section name at +{off}")
            name = strtab[off:end].decode("latin1")
        if is_disallowed_section(name):
            bad.append(name)
    return bad


def check_coff(buf: bytes) -> list[str]:
    if len(buf) < 20:
        raise ValueError("truncated COFF header")
    sig1, sig2 = struct.unpack_from("<HH", buf, 0)
    if sig1 == 0x0000 and sig2 == 0xFFFF:
        if len(buf) < 56:
            raise ValueError("truncated COFF extended /bigobj header")
        version, machine = struct.unpack_from("<HH", buf, 4)
        clsid = buf[12:28]
        if version < 2 or clsid != BIGOBJ_CLSID or machine not in COFF_MACHINES:
            raise ValueError(
                f"unsupported COFF anonymous object header (version={version}, machine=0x{machine:04x})"
            )
        nsects, symptr, nsyms = struct.unpack_from("<III", buf, 44)
        return _check_coff_sections(buf, 56, nsects, symptr, nsyms, 20)

    machine, nsects, _, symptr, nsyms, optsz, _ = struct.unpack_from("<HHIIIHH", buf, 0)
    if machine not in COFF_MACHINES:
        raise ValueError(f"unrecognized archive member object format (magic/machine=0x{machine:04x})")
    return _check_coff_sections(buf, 20 + optsz, nsects, symptr, nsyms, 18)


def _looks_like_object(body: bytes) -> bool:
    if len(body) >= 4:
        if body.startswith((b"\x7fELF", b"!<arch>\n", b"<bigaf>\n")):
            return True
        if struct.unpack_from("<I", body, 0)[0] in MACHO_MAGICS:
            return True
        if struct.unpack_from(">I", body, 0)[0] in (0xCAFEBABE, 0xCAFEBABF):
            return True
        if body[:4] == b"\x00\x00\xff\xff":
            return True
    if len(body) >= 20:
        m = struct.unpack_from("<H", body, 0)[0]
        if m in COFF_MACHINES:
            try:
                check_coff(body)
                return True
            except Exception:
                pass
    return False


def _validate_bsd_symdef(name: str, body: bytes) -> set[int]:
    if _looks_like_object(body):
        raise ValueError(f"binary object disguised as BSD {name} table")
    is64 = "64" in name
    len_sz = 8 if is64 else 4
    entry_sz = 16 if is64 else 8
    fmt = "<Q" if is64 else "<I"
    if len(body) < 2 * len_sz:
        raise ValueError(f"truncated BSD {name} symbol table")
    ran_bytes = struct.unpack_from(fmt, body, 0)[0]
    if ran_bytes % entry_sz != 0 or len_sz + ran_bytes + len_sz > len(body):
        raise ValueError(f"malformed BSD {name} ranlib array size")
    str_off_base = len_sz + ran_bytes
    str_bytes = struct.unpack_from(fmt, body, str_off_base)[0]
    if str_off_base + len_sz + str_bytes > len(body):
        raise ValueError(f"malformed BSD {name} string table size")
    count = ran_bytes // entry_sz
    offsets: set[int] = set()
    for i in range(count):
        base = len_sz + i * entry_sz
        if is64:
            _, m_off = struct.unpack_from("<QQ", body, base)
        else:
            _, m_off = struct.unpack_from("<II", body, base)
        offsets.add(m_off)
    return offsets


def _validate_sysv_first_slash(is64: bool, body: bytes) -> set[int]:
    if len(body) == 0:
        return set()
    if _looks_like_object(body):
        raise ValueError("binary object disguised as archive `/` symbol table")
    width = 8 if is64 else 4
    fmt = ">Q" if is64 else ">I"
    if len(body) < width:
        raise ValueError("truncated archive `/` symbol table")
    nsyms = struct.unpack_from(fmt, body, 0)[0]
    if width + width * nsyms > len(body):
        raise ValueError("malformed archive `/` symbol table count")
    offsets: set[int] = set()
    for i in range(nsyms):
        offsets.add(struct.unpack_from(fmt, body, width + i * width)[0])
    return offsets


def _validate_pe_second_slash(body: bytes, archive_len: int) -> set[int]:
    if _looks_like_object(body) or len(body) < 8:
        raise ValueError("malformed or disguised PE second `/` linker member")
    nmembers = struct.unpack_from("<I", body, 0)[0]
    if nmembers > archive_len // 60 or 4 + 4 * nmembers + 4 > len(body):
        raise ValueError("malformed PE second `/` member count")
    nsyms = struct.unpack_from("<I", body, 4 + 4 * nmembers)[0]
    if 4 + 4 * nmembers + 4 + 2 * nsyms > len(body):
        raise ValueError("malformed PE second `/` symbol count")
    return {struct.unpack_from("<I", body, 4 + 4 * i)[0] for i in range(nmembers)}


def _validate_sysv_longnames(body: bytes) -> None:
    if _looks_like_object(body):
        raise ValueError("binary object disguised as archive `//` string table")
    # SysV/GNU/PE `//` extended filename tables contain strictly printable text lines and newlines (no NUL/C0 binary bytes).
    for b in body:
        if b not in (0x0A, 0x0D) and not (0x20 <= b <= 0x7E):
            raise ValueError(f"non-ASCII/control byte 0x{b:02x} in archive `//` filename table")


def iter_ar_members(data: bytes):
    if not data.startswith(b"!<arch>\n"):
        raise ValueError("not a standard static archive (!<arch>)")
    pos = 8
    member_idx = 0
    slash_count = 0
    saw_long_names = False
    ext_names = b""
    expected_member_offsets: set[int] = set()
    actual_object_offsets: set[int] = set()

    while pos < len(data):
        hdr_off = pos
        if pos + 60 > len(data):
            raise ValueError(f"truncated ar member header at offset {pos}")
        hdr = data[pos : pos + 60]
        if hdr[58:60] != b"`\n":
            raise ValueError(f"corrupt ar member header magic at offset {pos}")
        raw_name = hdr[0:16].decode("latin1").rstrip(" ")
        size_str = hdr[48:58].decode("latin1").strip()
        if not size_str.isdigit():
            raise ValueError(f"invalid ar member size {size_str!r} at offset {pos}")
        size = int(size_str)
        if pos + 60 + size > len(data):
            raise ValueError(f"truncated ar member payload at offset {pos} (size={size})")
        body = data[pos + 60 : pos + 60 + size]
        pos += 60 + size + (size & 1)
        if pos > len(data):
            raise ValueError("truncated ar trailing alignment byte")

        cur_idx = member_idx
        member_idx += 1

        if raw_name in BSD_SYMDEF_NAMES:
            if cur_idx != 0:
                raise ValueError(f"unexpected BSD symbol table {raw_name!r} at member index {cur_idx}")
            expected_member_offsets |= _validate_bsd_symdef(raw_name, body)
            continue

        if raw_name in ("/", "/SYM64/"):
            if cur_idx != slash_count or slash_count >= 2 or saw_long_names:
                raise ValueError(f"unexpected archive symbol table {raw_name!r} at member index {cur_idx}")
            if slash_count == 0:
                expected_member_offsets |= _validate_sysv_first_slash(raw_name == "/SYM64/", body)
            else:
                if raw_name != "/":
                    raise ValueError("unexpected second `/SYM64/` member")
                expected_member_offsets |= _validate_pe_second_slash(body, len(data))
            slash_count += 1
            continue

        if raw_name == "//":
            if cur_idx != slash_count or saw_long_names:
                raise ValueError(f"unexpected archive `//` string table at member index {cur_idx}")
            _validate_sysv_longnames(body)
            saw_long_names = True
            ext_names = body
            continue

        if raw_name.startswith("#1/"):
            if not raw_name[3:].isdigit():
                raise ValueError(f"invalid BSD extended ar member name {raw_name!r}")
            nlen = int(raw_name[3:])
            if nlen <= 0 or nlen > 4096 or nlen > len(body):
                raise ValueError(f"BSD extended ar filename length {nlen} invalid at offset {hdr_off}")
            mname = body[:nlen].rstrip(b"\x00").decode("latin1")
            body = body[nlen:]
            if mname in BSD_SYMDEF_NAMES:
                if cur_idx != 0:
                    raise ValueError(f"unexpected BSD extended symbol table {mname!r} at member index {cur_idx}")
                expected_member_offsets |= _validate_bsd_symdef(mname, body)
                continue
        elif raw_name.startswith("/") and raw_name[1:].isdigit():
            off = int(raw_name[1:])
            if not saw_long_names or off >= len(ext_names):
                raise ValueError(f"SysV extended ar filename /{off} out of range")
            end = ext_names.find(b"/\n", off)
            if end == -1:
                end = ext_names.find(b"\n", off)
            mname = ext_names[off : (end if end != -1 else len(ext_names))].decode("latin1")
        else:
            mname = raw_name.rstrip("/")

        actual_object_offsets.add(hdr_off)
        yield mname, body

    dangling = expected_member_offsets - actual_object_offsets
    if dangling:
        raise ValueError(
            f"archive symbol table references non-object member offset(s): {sorted(dangling)[:5]}"
        )


def inspect_member(body: bytes) -> list[str]:
    if len(body) < 4:
        raise ValueError(f"truncated archive object member ({len(body)} bytes)")
    if body.startswith(b"\x7fELF"):
        return check_elf(body)
    magic_le = struct.unpack_from("<I", body, 0)[0]
    if magic_le in MACHO_MAGICS:
        return check_macho(body)
    return check_coff(body)


failures: list[str] = []
for archive_path in sys.argv[1:]:
    try:
        with open(archive_path, "rb") as fh:
            raw_ar = fh.read()
        member_count = 0
        for mname, body in iter_ar_members(raw_ar):
            member_count += 1
            try:
                bad = inspect_member(body)
            except Exception as exc:
                failures.append(f"{archive_path}({mname}): verification error: {exc}")
                continue
            if bad:
                failures.append(f"{archive_path}({mname}): prohibited sections: {', '.join(sorted(set(bad)))}")
        if member_count == 0:
            failures.append(f"{archive_path}: archive contained zero object members")
    except Exception as exc:
        failures.append(f"{archive_path}: archive error: {exc}")

if failures:
    print("error: static archive LTO bitcode verification failed:", file=sys.stderr)
    for item in failures[:25]:
        print(f"  {item}", file=sys.stderr)
    sys.exit(1)
PY
}

for archive in "$@"; do
	if [ ! -f "$archive" ]; then
		echo "error: archive not found: $archive" >&2
		exit 1
	fi
	run_objcopy \
		--wildcard \
		'--remove-section=.llvmbc' \
		'--remove-section=.llvmcmd' \
		'--remove-section=.llvm.lto*' \
		'--remove-section=.gnu.lto_*' \
		'--remove-section=.gnu.debuglto_*' \
		'--remove-section=__LLVM,__bitcode' \
		'--remove-section=__LLVM,__cmdline' \
		'--remove-section=__GNU_LTO,*' \
		"$archive"
done

verify_no_lto_sections "$@"
