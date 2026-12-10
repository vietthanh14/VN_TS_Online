import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import zipfile

from common import resolve_game_lang_cfg
from compile_dex import compile_dex

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAMES_JSON = os.path.join(ROOT, "games.json")
BUILD_DIR = os.path.join(ROOT, "build")
DIST_DIR = os.path.join(ROOT, "dist")
KEYSTORE = os.path.join(ROOT, "keystore", "vn_ts_online.keystore")
DEX_PATH = os.path.join(BUILD_DIR, "classes_vn.dex")

SDK_ROOT = os.path.join(os.environ["LOCALAPPDATA"], "Android", "Sdk")
BUILD_TOOLS = os.path.join(SDK_ROOT, "build-tools", "36.0.0")
ZIPALIGN = os.path.join(BUILD_TOOLS, "zipalign.exe")
APKSIGNER = os.path.join(BUILD_TOOLS, "apksigner.bat")
AAPT2 = os.path.join(BUILD_TOOLS, "aapt2.exe")

NO_IDX = 0xFFFFFFFF


def _decode_str_pool(axml: bytes, sp_off: int):
    sp_type, sp_hdr, sp_size, str_cnt, style_cnt, flags, str_start, _ = struct.unpack_from(
        "<HHIIIIII", axml, sp_off
    )
    assert sp_type == 0x0001 and style_cnt == 0, f"Unexpected StringPool: type={hex(sp_type)} style_cnt={style_cnt}"
    is_utf8 = bool(flags & (1 << 8))
    offsets = struct.unpack_from(f"<{str_cnt}I", axml, sp_off + sp_hdr)
    strings = []
    base = sp_off + str_start
    for rel in offsets:
        p = base + rel
        if is_utf8:
            c = axml[p]
            p += 1
            if c & 0x80:
                p += 1
            bl = axml[p]
            p += 1
            if bl & 0x80:
                bl = ((bl & 0x7F) << 8) | axml[p]
                p += 1
            strings.append(axml[p : p + bl].decode("utf-8"))
        else:
            cl = struct.unpack_from("<H", axml, p)[0]
            p += 2
            if cl & 0x8000:
                cl = ((cl & 0x7FFF) << 16) | struct.unpack_from("<H", axml, p)[0]
                p += 2
            strings.append(axml[p : p + cl * 2].decode("utf-16le"))
    return sp_hdr, sp_size, flags, is_utf8, strings


def _encode_str_pool(flags: int, is_utf8: bool, strings: list[str]) -> bytes:
    offsets = []
    blob = bytearray()
    for s in strings:
        offsets.append(len(blob))
        if is_utf8:
            u8 = s.encode("utf-8")
            u16_len = len(s.encode("utf-16le")) // 2
            if u16_len >= 0x80:
                blob.append(((u16_len >> 8) & 0x7F) | 0x80)
                blob.append(u16_len & 0xFF)
            else:
                blob.append(u16_len)
            if len(u8) >= 0x80:
                blob.append(((len(u8) >> 8) & 0x7F) | 0x80)
                blob.append(len(u8) & 0xFF)
            else:
                blob.append(len(u8))
            blob.extend(u8)
            blob.append(0)
        else:
            u16 = s.encode("utf-16le")
            cl = len(u16) // 2
            if cl >= 0x8000:
                blob.extend(struct.pack("<HH", ((cl >> 16) & 0x7FFF) | 0x8000, cl & 0xFFFF))
            else:
                blob.extend(struct.pack("<H", cl))
            blob.extend(u16)
            blob.extend(b"\x00\x00")
    while len(blob) % 4 != 0:
        blob.append(0)
    hdr_sz = 28
    str_start = hdr_sz + len(strings) * 4
    total_sz = str_start + len(blob)
    hdr = struct.pack("<HHIIIIII", 0x0001, hdr_sz, total_sz, len(strings), 0, flags, str_start, 0)
    off_bytes = struct.pack(f"<{len(offsets)}I", *offsets)
    return hdr + off_bytes + bytes(blob)


def _shift_idx(val: int, threshold: int | None) -> int:
    if threshold is not None and val != NO_IDX and val >= threshold:
        return val + 1
    return val


def _find_app_label_resid(axml: bytes, xml_start: int, app_tag_idx: int, label_attr_idx: int | None):
    if label_attr_idx is None:
        return None
    pos = xml_start
    while pos < len(axml):
        nt, nhdr, nsz = struct.unpack_from("<HHI", axml, pos)
        if nt == 0x0102:
            _, name, attr_start, attr_sz, attr_cnt, _, _, _ = struct.unpack_from("<IIHHHHHH", axml, pos + nhdr)
            if name == app_tag_idx:
                for ai in range(attr_cnt):
                    off = pos + nhdr + attr_start + ai * attr_sz
                    _, a_name, _, _, _, a_type, a_data = struct.unpack_from("<IIIHBBI", axml, off)
                    if a_name == label_attr_idx and a_type == 0x01:
                        return a_data
        pos += nsz
    return None


def patch_android_manifest(axml: bytes, cfg: dict) -> bytes:
    ctype, chdr, csize = struct.unpack_from("<HHI", axml, 0)
    assert ctype == 0x0003 and csize == len(axml)

    sp_off = chdr
    _, sp_size, flags, is_utf8, strings = _decode_str_pool(axml, sp_off)

    rm_off = sp_off + sp_size
    rm_type, rm_hdr, rm_size = struct.unpack_from("<HHI", axml, rm_off)
    assert rm_type == 0x0180
    rm_cnt = (rm_size - rm_hdr) // 4
    res_ids = list(struct.unpack_from(f"<{rm_cnt}I", axml, rm_off + rm_hdr))

    # 1. String pool in-place replacements
    replacements: dict[str, str] = cfg["manifest_replacements"]
    found = set()
    for i, s in enumerate(strings):
        if s in replacements:
            strings[i] = replacements[s]
            found.add(s)
    missing = set(replacements) - found
    assert not missing, f"Missing strings in AndroidManifest.xml: {missing}"

    # Detect original <application> label resource ID before inserting/shifting indices
    xml_start = rm_off + rm_size
    orig_app_tag_idx = strings.index("application")
    orig_label_attr_idx = res_ids.index(0x01010001) if 0x01010001 in res_ids else None
    app_label_res_id = _find_app_label_resid(axml, xml_start, orig_app_tag_idx, orig_label_attr_idx)

    # 2. Ensure usesCleartextTraffic (0x010104ec) exists in ResourceMap
    if 0x010104EC in res_ids:
        cleartext_idx = res_ids.index(0x010104EC)
        insert_idx = None
    else:
        insert_idx = len(res_ids)
        strings.insert(insert_idx, "usesCleartextTraffic")
        res_ids.append(0x010104EC)
        cleartext_idx = insert_idx

    # 3. Append display_name at end of StringPool
    label_idx = len(strings)
    strings.append(cfg["display_name"])

    android_ns_idx = strings.index("http://schemas.android.com/apk/res/android")
    app_tag_idx = strings.index("application")
    label_attr_idx = res_ids.index(0x01010001) if 0x01010001 in res_ids else None

    new_chunks = bytearray()
    pos = xml_start
    cleartext_ok = False
    label_patched_count = 0

    while pos < len(axml):
        nt, nhdr, nsz = struct.unpack_from("<HHI", axml, pos)
        chunk = bytearray(axml[pos : pos + nsz])
        pos += nsz

        comment = struct.unpack_from("<I", chunk, 12)[0]
        struct.pack_into("<I", chunk, 12, _shift_idx(comment, insert_idx))

        if nt in (0x0100, 0x0101):
            prefix, uri = struct.unpack_from("<II", chunk, nhdr)
            struct.pack_into("<II", chunk, nhdr, _shift_idx(prefix, insert_idx), _shift_idx(uri, insert_idx))

        elif nt == 0x0103:
            ns, name = struct.unpack_from("<II", chunk, nhdr)
            struct.pack_into("<II", chunk, nhdr, _shift_idx(ns, insert_idx), _shift_idx(name, insert_idx))

        elif nt == 0x0104:
            data_idx, tsz, tres0, ttype, tdata = struct.unpack_from("<IHBBI", chunk, nhdr)
            data_idx = _shift_idx(data_idx, insert_idx)
            if ttype == 0x03:
                tdata = _shift_idx(tdata, insert_idx)
            struct.pack_into("<IHBBI", chunk, nhdr, data_idx, tsz, tres0, ttype, tdata)

        elif nt == 0x0102:
            ns, name, attr_start, attr_sz, attr_cnt, id_i, cls_i, sty_i = struct.unpack_from(
                "<IIHHHHHH", chunk, nhdr
            )
            ns = _shift_idx(ns, insert_idx)
            name = _shift_idx(name, insert_idx)
            struct.pack_into("<II", chunk, nhdr, ns, name)

            attrs_base = nhdr + attr_start
            attrs = []
            for ai in range(attr_cnt):
                off = attrs_base + ai * attr_sz
                a_ns, a_name, a_raw, a_sz, a_res0, a_type, a_data = struct.unpack_from("<IIIHBBI", chunk, off)
                a_ns = _shift_idx(a_ns, insert_idx)
                a_name = _shift_idx(a_name, insert_idx)
                a_raw = _shift_idx(a_raw, insert_idx)
                if a_type == 0x03:
                    a_data = _shift_idx(a_data, insert_idx)
                if (
                    app_label_res_id is not None
                    and label_attr_idx is not None
                    and a_name == label_attr_idx
                    and a_type == 0x01
                    and a_data == app_label_res_id
                ):
                    a_raw = label_idx
                    a_type = 0x03
                    a_data = label_idx
                    label_patched_count += 1
                attrs.append((a_ns, a_name, a_raw, a_sz, a_res0, a_type, a_data))

            if name == app_tag_idx:
                replaced_existing = False
                for ai, (a_ns, a_name, _, a_sz, a_res0, _, _) in enumerate(attrs):
                    if a_name == cleartext_idx:
                        attrs[ai] = (a_ns, a_name, NO_IDX, a_sz, a_res0, 0x12, 0xFFFFFFFF)
                        replaced_existing = True
                        cleartext_ok = True
                        break
                if replaced_existing:
                    for ai, a in enumerate(attrs):
                        struct.pack_into("<IIIHBBI", chunk, attrs_base + ai * attr_sz, *a)
                else:
                    insert_pos = len(attrs)
                    for ai, (_, a_name, _, _, _, _, _) in enumerate(attrs):
                        rid = res_ids[a_name] if a_name < len(res_ids) else 0xFFFFFFFF
                        if rid > 0x010104EC:
                            insert_pos = ai
                            break
                    attrs.insert(insert_pos, (android_ns_idx, cleartext_idx, NO_IDX, 8, 0, 0x12, 0xFFFFFFFF))
                    attr_cnt += 1
                    if id_i > 0 and id_i >= insert_pos + 1:
                        id_i += 1
                    if cls_i > 0 and cls_i >= insert_pos + 1:
                        cls_i += 1
                    if sty_i > 0 and sty_i >= insert_pos + 1:
                        sty_i += 1
                    new_chunk = bytearray(chunk[:attrs_base])
                    for a in attrs:
                        new_chunk.extend(struct.pack("<IIIHBBI", *a))
                    struct.pack_into("<I", new_chunk, 4, len(new_chunk))
                    struct.pack_into("<HHHH", new_chunk, nhdr + 12, attr_cnt, id_i, cls_i, sty_i)
                    chunk = new_chunk
                    cleartext_ok = True
            else:
                for ai, a in enumerate(attrs):
                    struct.pack_into("<IIIHBBI", chunk, attrs_base + ai * attr_sz, *a)

        new_chunks.extend(chunk)

    assert cleartext_ok, "Did not patch <application> usesCleartextTraffic"
    assert label_patched_count >= 1, "Did not patch android:label"

    sp_bytes = _encode_str_pool(flags, is_utf8, strings)
    rm_new_sz = rm_hdr + len(res_ids) * 4
    rm_bytes = struct.pack("<HHI", 0x0180, rm_hdr, rm_new_sz) + struct.pack(f"<{len(res_ids)}I", *res_ids)
    body = sp_bytes + rm_bytes + bytes(new_chunks)
    return struct.pack("<HHI", 0x0003, chdr, chdr + len(body)) + body


def patch_global_metadata(meta: bytes, old_prefix: bytes, new_prefix: bytes) -> bytes:
    assert len(old_prefix) == len(new_prefix), f"URL prefix length mismatch: {len(old_prefix)} != {len(new_prefix)}"
    magic, _, lit_off, lit_sz, lit_data_off, _ = struct.unpack_from("<IIIIII", meta, 0)
    assert magic == 0xFAB11BAF, f"Unexpected global-metadata magic: {hex(magic)}"
    n_lit = lit_sz // 8
    patched = bytearray(meta)
    hits = 0
    for i in range(n_lit):
        length, data_idx = struct.unpack_from("<II", meta, lit_off + i * 8)
        abs_off = lit_data_off + data_idx
        if meta[abs_off : abs_off + length] == old_prefix:
            patched[abs_off : abs_off + length] = new_prefix
            hits += 1
    assert hits == 1, f"Expected 1 literal match for {old_prefix!r}, got {hits}"
    return bytes(patched)


def patch_resources_arsc(arsc: bytes, orig_pkg: str, new_pkg: str) -> bytes:
    old_name = orig_pkg.encode("utf-16le")
    new_name = new_pkg.encode("utf-16le")
    assert len(new_name) <= 254
    patched = bytearray(arsc)
    off = patched.find(old_name)
    assert off >= 12, f"Package name {orig_pkg} not found in resources.arsc"
    ptype, _, _, pid = struct.unpack_from("<HHII", patched, off - 12)
    assert ptype == 0x0200 and pid == 0x7F, f"Unexpected ResTable_package header at {off-12}"
    patched[off : off + 256] = new_name + b"\x00" * (256 - len(new_name))
    return bytes(patched)


def build_game_apk(game_id: str, lang: str, game_cfg: dict):
    cfg = resolve_game_lang_cfg(game_id, game_cfg, lang)
    print(f"\n==================== BUILD APK {game_id}/{lang} -> {cfg['output_apk']} ====================")
    base_apk = cfg["base_apk"]
    vndata_dir = os.path.join(BUILD_DIR, "vndata", game_id, lang)
    assert os.path.exists(base_apk), f"Missing {base_apk}"
    assert os.path.isdir(vndata_dir), f"Missing {vndata_dir} — run prepare_vndata.py first"
    assert os.path.exists(KEYSTORE), f"Missing {KEYSTORE}"

    os.makedirs(DIST_DIR, exist_ok=True)
    unsigned_apk = os.path.join(BUILD_DIR, f"{game_id}_{lang}_unsigned.apk")
    aligned_apk = os.path.join(BUILD_DIR, f"{game_id}_{lang}_aligned.apk")
    out_apk = os.path.join(DIST_DIR, cfg["output_apk"])

    dex_bytes = open(DEX_PATH, "rb").read()
    old_prefix = cfg["cdn_old_prefix"].encode("utf-8")
    new_prefix = cfg["cdn_new_prefix"].encode("utf-8")

    with zipfile.ZipFile(base_apk, "r") as zin:
        existing_dexes = [n for n in zin.namelist() if re.fullmatch(r"classes\d*\.dex", n)]
        next_dex_idx = len(existing_dexes) + 1
        new_dex_name = f"classes{next_dex_idx}.dex"

        manifest_patched = patch_android_manifest(zin.read("AndroidManifest.xml"), cfg)
        metadata_patched = patch_global_metadata(
            zin.read("assets/bin/Data/Managed/Metadata/global-metadata.dat"), old_prefix, new_prefix
        )
        arsc_patched = patch_resources_arsc(zin.read("resources.arsc"), cfg["orig_package"], cfg["new_package"])

        with zipfile.ZipFile(unsigned_apk, "w") as zout:
            for info in zin.infolist():
                name = info.filename
                if name.startswith("META-INF/") and (
                    name == "META-INF/MANIFEST.MF" or name.endswith((".SF", ".RSA", ".DSA", ".EC"))
                ):
                    continue
                if name == "AndroidManifest.xml":
                    zi = zipfile.ZipInfo(name, date_time=info.date_time)
                    zi.compress_type = info.compress_type
                    zout.writestr(zi, manifest_patched)
                elif name == "resources.arsc":
                    zi = zipfile.ZipInfo(name, date_time=info.date_time)
                    zi.compress_type = info.compress_type
                    zout.writestr(zi, arsc_patched)
                elif name == "assets/bin/Data/Managed/Metadata/global-metadata.dat":
                    zi = zipfile.ZipInfo(name, date_time=info.date_time)
                    zi.compress_type = info.compress_type
                    zout.writestr(zi, metadata_patched)
                else:
                    zi = zipfile.ZipInfo(name, date_time=info.date_time)
                    zi.compress_type = info.compress_type
                    zi.external_attr = info.external_attr
                    zout.writestr(zi, zin.read(name))

            zi = zipfile.ZipInfo(new_dex_name, date_time=(2026, 12, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zout.writestr(zi, dex_bytes)

            added_vn = 0
            for root, _, files in os.walk(vndata_dir):
                for fn in sorted(files):
                    fp = os.path.join(root, fn)
                    rel = os.path.relpath(fp, vndata_dir).replace("\\", "/")
                    arcname = f"assets/VNData/{rel}"
                    zi = zipfile.ZipInfo(arcname, date_time=(2026, 12, 1, 0, 0, 0))
                    zi.compress_type = zipfile.ZIP_STORED if fn.endswith(".lz4") else zipfile.ZIP_DEFLATED
                    zout.writestr(zi, open(fp, "rb").read())
                    added_vn += 1
            print(f"[OK] Packed {new_dex_name} + {added_vn} VNData assets")

    subprocess.run([ZIPALIGN, "-p", "-f", "4", unsigned_apk, aligned_apk], check=True)
    subprocess.run(
        [
            APKSIGNER,
            "sign",
            "--ks",
            KEYSTORE,
            "--ks-pass",
            "pass:tsm_vn_2026",
            "--key-pass",
            "pass:tsm_vn_2026",
            "--out",
            out_apk,
            aligned_apk,
        ],
        check=True,
    )
    for tmp in (unsigned_apk, aligned_apk):
        if os.path.exists(tmp):
            os.remove(tmp)

    print(f"[OK] Built & signed: {out_apk} ({os.path.getsize(out_apk):,} bytes)")
    subprocess.run([APKSIGNER, "verify", "--verbose", out_apk], check=True)

    badging = subprocess.check_output([AAPT2, "dump", "badging", out_apk], text=True, encoding="utf-8", errors="replace")
    for line in badging.splitlines()[:25]:
        if line.startswith(("package:", "application-label:")):
            print(" ", line)
    xmltree = subprocess.check_output(
        [AAPT2, "dump", "xmltree", out_apk, "--file", "AndroidManifest.xml"],
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    for line in xmltree.splitlines():
        if any(k in line for k in ("package=", "usesCleartextTraffic", "VnApplication", "authorities", "cct.", "android:label", "DYNAMIC_RECEIVER")):
            print(" ", line.strip())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--game", default="all", help="tsm_tw | tsn_tw | all")
    parser.add_argument("--lang", default="all", help="vi | th | en | all")
    args = parser.parse_args()

    compile_dex()

    top_cfg = json.load(open(GAMES_JSON, "r", encoding="utf-8"))
    games = top_cfg["games"]
    all_langs = top_cfg.get("languages", ["vi", "th", "en"])
    targets = list(games.keys()) if args.game == "all" else [args.game]
    target_langs = list(all_langs) if args.lang == "all" else [args.lang]
    for gid in targets:
        assert gid in games, f"Unknown game '{gid}'"
        for lang in target_langs:
            build_game_apk(gid, lang, games[gid])


if __name__ == "__main__":
    main()
