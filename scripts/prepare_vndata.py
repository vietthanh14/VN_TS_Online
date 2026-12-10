import argparse
import json
import os
import shutil
import urllib.request
import zipfile

from common import (
    aes_decrypt_lua,
    compile_dat_with_catalog,
    lz4stream_decode,
    lz4stream_encode,
    md5_upper,
    resolve_game_lang_cfg,
    resolve_table_id,
    sha256_lower,
    translate_common_string_lua,
    validate_dat_pair,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAMES_JSON = os.path.join(ROOT, "games.json")
BUILD_DIR = os.path.join(ROOT, "build")
DIST_DIR = os.path.join(ROOT, "dist")


def _compute_effective_revision(
    cfg: dict,
    data_ver: str,
    zip_sha: str,
    existing_entry: dict | None,
) -> int:
    base_rev = int(cfg.get("revision", 1))
    if not isinstance(existing_entry, dict):
        return base_rev
    if existing_entry.get("data_ver") != data_ver:
        return base_rev
    prev_rev = int(existing_entry.get("revision", base_rev))
    prev_sha = str(existing_entry.get("zip_sha256", "")).lower()
    if prev_sha and prev_sha != zip_sha.lower():
        return max(base_rev, prev_rev + 1)
    return max(base_rev, prev_rev)


def _load_src_lua(game_id: str, cfg: dict) -> bytes:
    if "lua_string_src" in cfg and os.path.exists(cfg["lua_string_src"]):
        src_plain = open(cfg["lua_string_src"], "rb").read()
        enc_ref = cfg.get("lua_string_enc_ref")
        if enc_ref and os.path.exists(enc_ref):
            ref_enc = open(enc_ref, "rb").read()
            assert aes_decrypt_lua(ref_enc) == src_plain, f"{game_id}: encrypted reference mismatch"
        return src_plain

    cache_p = os.path.join(BUILD_DIR, "cache", f"{game_id}_{cfg['data_ver']}_string_orig.lua")
    os.makedirs(os.path.dirname(cache_p), exist_ok=True)
    if os.path.exists(cache_p):
        return open(cache_p, "rb").read()

    lua_url = cfg.get("lua_string_url") or cfg["lua_string_url_template"].format(data_ver=cfg["data_ver"])
    enc_live = urllib.request.urlopen(lua_url, timeout=15).read()
    src_plain = aes_decrypt_lua(enc_live)
    open(cache_p, "wb").write(src_plain)
    return src_plain


def prepare_game_lang(
    game_id: str,
    lang: str,
    game_cfg: dict,
    top_cfg: dict,
    existing_entry: dict | None = None,
    verified_talk_cdn: set[str] | None = None,
) -> dict:
    cfg = resolve_game_lang_cfg(game_id, game_cfg, lang)
    print(f"\n==================== PREPARE {game_id}/{lang} (DataVer {cfg['data_ver']}) ====================")

    orig_ab = cfg["orig_assetbundles"]
    has_shine = bool(cfg.get("collect_warrior_has_shine", False))
    catalog_dir = top_cfg["localization_root"]

    vndata_dir = os.path.join(BUILD_DIR, "vndata", game_id, lang)
    shutil.rmtree(vndata_dir, ignore_errors=True)
    os.makedirs(vndata_dir, exist_ok=True)

    # 1. Compile & validate Data/*.dat directly from catalog
    for rel in cfg["dat_files"]:
        orig_p = os.path.join(orig_ab, rel)
        dst = os.path.join(vndata_dir, rel)
        tid = resolve_table_id(rel)
        cstats = compile_dat_with_catalog(
            tid,
            orig_p,
            dst,
            game_id,
            catalog_dir,
            strict_hash=True,
            lang=lang,
        )
        info = validate_dat_pair(orig_p, dst, rel, has_shine)
        if lang == "vi":
            assert info["remaining_cjk"] == 0, (
                f"{game_id}/vi {rel} still has {info['remaining_cjk']} CJK records"
            )
        print(
            f"  [OK] {rel:34s} recs={info['records']:6d} applied={cstats['applied']:6d} "
            f"size={info['size']:8d} remaining_cjk={info['remaining_cjk']}"
        )

    # 2. Compile, validate, LZ4-encode & round-trip verify CompreseData/Talk_C.dat
    for rel in cfg["comprese_files"]:
        orig_p = os.path.join(orig_ab, rel)
        dst_raw = os.path.join(vndata_dir, rel)
        tid = resolve_table_id(rel)
        cstats = compile_dat_with_catalog(
            tid,
            orig_p,
            dst_raw,
            game_id,
            catalog_dir,
            strict_hash=True,
            lang=lang,
        )
        info = validate_dat_pair(orig_p, dst_raw, rel, has_shine)
        if lang == "vi":
            assert info["remaining_cjk"] == 0, (
                f"{game_id}/vi {rel} still has {info['remaining_cjk']} CJK records"
            )

        if verified_talk_cdn is None or game_id not in verified_talk_cdn:
            cdn_lz4_url = f"{cfg['cdn_old_prefix']}{cfg['data_ver']}/ResourcesPacked/{rel}.lz4"
            cdn_lz4 = urllib.request.urlopen(cdn_lz4_url, timeout=15).read()
            cdn_dec = lz4stream_decode(cdn_lz4)
            orig_raw = open(orig_p, "rb").read()
            assert cdn_dec == orig_raw, f"Live CDN {rel}.lz4 decode mismatch vs {orig_p}"
            if verified_talk_cdn is not None:
                verified_talk_cdn.add(game_id)

        vn_raw = open(dst_raw, "rb").read()
        os.remove(dst_raw)
        vn_lz4 = lz4stream_encode(vn_raw)
        assert lz4stream_decode(vn_lz4) == vn_raw, f"Round-trip LZ4 mismatch for {rel}"

        lz4_dst = os.path.join(vndata_dir, rel + ".lz4")
        os.makedirs(os.path.dirname(lz4_dst), exist_ok=True)
        open(lz4_dst, "wb").write(vn_lz4)
        uncomp_md5 = md5_upper(vn_raw)
        open(os.path.join(vndata_dir, rel + ".meta"), "w", encoding="utf-8").write(
            f"{uncomp_md5}|{len(vn_raw)}\n"
        )
        print(
            f"  [OK] {rel:34s} recs={info['records']:6d} applied={cstats['applied']:6d} "
            f"raw={len(vn_raw)} -> lz4={len(vn_lz4)} remaining_cjk={info['remaining_cjk']} md5={uncomp_md5}"
        )

    # 3. Encrypt localized LuaScripts/Lua/Common/string.lua
    src_plain = _load_src_lua(game_id, cfg)
    loc_lua_enc = translate_common_string_lua(src_plain, lang=lang)
    lua_dst = os.path.join(vndata_dir, "LuaScripts", "Lua", "Common", "string.lua")
    os.makedirs(os.path.dirname(lua_dst), exist_ok=True)
    open(lua_dst, "wb").write(loc_lua_enc)
    print(f"  [OK] LuaScripts/Lua/Common/string.lua encrypted ({lang}, {len(loc_lua_enc)} bytes)")

    # 4. Build deterministic OTA zip in dist/
    os.makedirs(DIST_DIR, exist_ok=True)
    zip_name = f"vndata_{game_id}_{lang}_{cfg['data_ver']}.zip"
    zip_path = os.path.join(DIST_DIR, zip_name)
    with zipfile.ZipFile(zip_path, "w") as zout:
        for sub in ("Data", "CompreseData", "LuaScripts"):
            sub_dir = os.path.join(vndata_dir, sub)
            if not os.path.isdir(sub_dir):
                continue
            for root, _, files in os.walk(sub_dir):
                for fn in sorted(files):
                    fp = os.path.join(root, fn)
                    arc = os.path.relpath(fp, vndata_dir).replace("\\", "/")
                    zi = zipfile.ZipInfo(arc, date_time=(2026, 12, 1, 0, 0, 0))
                    zi.compress_type = zipfile.ZIP_STORED if fn.endswith(".lz4") else zipfile.ZIP_DEFLATED
                    zout.writestr(zi, open(fp, "rb").read())

    zip_bytes = open(zip_path, "rb").read()
    zip_sha = sha256_lower(zip_bytes)
    effective_rev = _compute_effective_revision(cfg, cfg["data_ver"], zip_sha, existing_entry)

    # 5. Write proxy_config.properties using the exact bundled revision & sha256
    props = [
        f"game_id={game_id}",
        f"lang={lang}",
        f"port={cfg['proxy_port']}",
        f"prefix={cfg['proxy_path_prefix']}",
        f"upstream={cfg['cdn_old_prefix']}",
        f"bundled_data_ver={cfg['data_ver']}",
        f"bundled_revision={effective_rev}",
        f"bundled_zip_sha256={zip_sha}",
        f"ota_manifest_url={top_cfg['ota_manifest_url']}",
    ]
    open(os.path.join(vndata_dir, "proxy_config.properties"), "w", encoding="utf-8").write(
        "\n".join(props) + "\n"
    )
    print(
        f"  [OK] OTA bundle: {zip_path} ({len(zip_bytes):,} bytes, rev={effective_rev}, sha256={zip_sha[:16]}...)"
    )

    return {
        "data_ver": cfg["data_ver"],
        "revision": effective_rev,
        "zip_url": f"{top_cfg['release_base_url']}{zip_name}",
        "zip_sha256": zip_sha,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--game", default="all", help="tsm_tw | tsn_tw | all")
    parser.add_argument("--lang", default="all", help="vi | th | en | all")
    args = parser.parse_args()

    top_cfg = json.load(open(GAMES_JSON, "r", encoding="utf-8"))
    games = top_cfg["games"]
    all_langs = top_cfg.get("languages", ["vi", "th", "en"])
    targets = list(games.keys()) if args.game == "all" else [args.game]
    target_langs = list(all_langs) if args.lang == "all" else [args.lang]

    manifest_path = os.path.join(DIST_DIR, "ota_manifest.json")
    manifest = json.load(open(manifest_path, "r", encoding="utf-8")) if os.path.exists(manifest_path) else {}

    verified_talk_cdn: set[str] = set()
    for gid in targets:
        assert gid in games, f"Unknown game '{gid}'"
        game_manifest = dict(manifest.get(gid, {}))
        langs_manifest = dict(game_manifest.get("languages", {}))
        for lang in target_langs:
            existing_entry = langs_manifest.get(lang)
            if existing_entry is None and lang == "vi" and "zip_url" in game_manifest:
                existing_entry = game_manifest
            langs_manifest[lang] = prepare_game_lang(
                gid,
                lang,
                games[gid],
                top_cfg,
                existing_entry=existing_entry,
                verified_talk_cdn=verified_talk_cdn,
            )

        vi_entry = langs_manifest.get("vi")
        updated_game_entry = {}
        if isinstance(vi_entry, dict):
            updated_game_entry.update(vi_entry)
        else:
            for k in ("data_ver", "revision", "zip_url", "zip_sha256"):
                if k in game_manifest:
                    updated_game_entry[k] = game_manifest[k]
        updated_game_entry["languages"] = langs_manifest
        manifest[gid] = updated_game_entry

    os.makedirs(DIST_DIR, exist_ok=True)
    open(manifest_path, "w", encoding="utf-8").write(json.dumps(manifest, indent=2) + "\n")
    print(f"\n[OK] Updated {manifest_path}")


if __name__ == "__main__":
    main()
