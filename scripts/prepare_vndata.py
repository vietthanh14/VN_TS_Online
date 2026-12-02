import argparse
import json
import os
import shutil
import urllib.request
import zipfile

from common import (
    aes_decrypt_lua,
    lz4stream_decode,
    lz4stream_encode,
    md5_upper,
    sha256_lower,
    translate_common_string_lua,
    validate_dat_pair,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAMES_JSON = os.path.join(ROOT, "games.json")
BUILD_DIR = os.path.join(ROOT, "build")
DIST_DIR = os.path.join(ROOT, "dist")


def prepare_game(game_id: str, cfg: dict, top_cfg: dict) -> dict:
    print(f"\n==================== PREPARE {game_id} (DataVer {cfg['data_ver']}) ====================")
    orig_ab = cfg["orig_assetbundles"]
    vn_ab = cfg["vn_assetbundles"]
    has_shine = bool(cfg.get("collect_warrior_has_shine", False))

    vndata_dir = os.path.join(BUILD_DIR, "vndata", game_id)
    shutil.rmtree(vndata_dir, ignore_errors=True)
    os.makedirs(vndata_dir, exist_ok=True)

    # 1. Validate & copy Data/*.dat
    for rel in cfg["dat_files"]:
        orig_p = os.path.join(orig_ab, rel)
        vn_p = os.path.join(vn_ab, rel)
        info = validate_dat_pair(orig_p, vn_p, rel, has_shine)
        dst = os.path.join(vndata_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(vn_p, dst)
        print(
            f"  [OK] {rel:34s} recs={info['records']:6d} size={info['size']:8d} remaining_cjk={info['remaining_cjk']}"
        )

    # 2. Validate, LZ4-encode & round-trip verify CompreseData/Talk_C.dat
    for rel in cfg["comprese_files"]:
        orig_p = os.path.join(orig_ab, rel)
        vn_p = os.path.join(vn_ab, rel)
        info = validate_dat_pair(orig_p, vn_p, rel, has_shine)

        cdn_lz4_url = f"{cfg['cdn_old_prefix']}{cfg['data_ver']}/ResourcesPacked/{rel}.lz4"
        cdn_lz4 = urllib.request.urlopen(cdn_lz4_url, timeout=15).read()
        cdn_dec = lz4stream_decode(cdn_lz4)
        orig_raw = open(orig_p, "rb").read()
        assert cdn_dec == orig_raw, f"Live CDN {rel}.lz4 decode mismatch vs {orig_p}"

        vn_raw = open(vn_p, "rb").read()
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
            f"  [OK] {rel:34s} recs={info['records']:6d} raw={len(vn_raw)} -> lz4={len(vn_lz4)} md5={uncomp_md5}"
        )

    # 3. Encrypt VN LuaScripts/Lua/Common/string.lua
    if "lua_string_src" in cfg:
        src_plain = open(cfg["lua_string_src"], "rb").read()
        if "lua_string_enc_ref" in cfg and os.path.exists(cfg["lua_string_enc_ref"]):
            ref_enc = open(cfg["lua_string_enc_ref"], "rb").read()
            assert aes_decrypt_lua(ref_enc) == src_plain, "Encrypted reference mismatch"
    else:
        cache_p = os.path.join(BUILD_DIR, "cache", f"{game_id}_string_orig.lua")
        os.makedirs(os.path.dirname(cache_p), exist_ok=True)
        if os.path.exists(cache_p):
            src_plain = open(cache_p, "rb").read()
        else:
            enc_live = urllib.request.urlopen(cfg["lua_string_url"], timeout=15).read()
            src_plain = aes_decrypt_lua(enc_live)
            open(cache_p, "wb").write(src_plain)
    vn_lua_enc = translate_common_string_lua(src_plain)
    lua_dst = os.path.join(vndata_dir, "LuaScripts", "Lua", "Common", "string.lua")
    os.makedirs(os.path.dirname(lua_dst), exist_ok=True)
    open(lua_dst, "wb").write(vn_lua_enc)
    print(f"  [OK] LuaScripts/Lua/Common/string.lua encrypted ({len(vn_lua_enc)} bytes)")

    # 4. Write proxy_config.properties
    props = [
        f"game_id={game_id}",
        f"port={cfg['proxy_port']}",
        f"prefix={cfg['proxy_path_prefix']}",
        f"upstream={cfg['cdn_old_prefix']}",
        f"bundled_data_ver={cfg['data_ver']}",
        f"bundled_revision={cfg['revision']}",
        f"ota_manifest_url={top_cfg['ota_manifest_url']}",
    ]
    open(os.path.join(vndata_dir, "proxy_config.properties"), "w", encoding="utf-8").write(
        "\n".join(props) + "\n"
    )

    # 5. Build OTA zip in dist/
    os.makedirs(DIST_DIR, exist_ok=True)
    zip_name = f"vndata_{game_id}_{cfg['data_ver']}.zip"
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
    print(f"  [OK] OTA bundle: {zip_path} ({len(zip_bytes):,} bytes, sha256={zip_sha[:16]}...)")

    return {
        "data_ver": cfg["data_ver"],
        "revision": cfg["revision"],
        "zip_url": f"{top_cfg['release_base_url']}{zip_name}",
        "zip_sha256": zip_sha,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--game", default="all", help="tsm_tw | tsn_tw | all")
    args = parser.parse_args()

    top_cfg = json.load(open(GAMES_JSON, "r", encoding="utf-8"))
    games = top_cfg["games"]
    targets = list(games.keys()) if args.game == "all" else [args.game]

    manifest_path = os.path.join(DIST_DIR, "ota_manifest.json")
    manifest = json.load(open(manifest_path, "r", encoding="utf-8")) if os.path.exists(manifest_path) else {}

    for gid in targets:
        assert gid in games, f"Unknown game '{gid}'"
        manifest[gid] = prepare_game(gid, games[gid], top_cfg)

    os.makedirs(DIST_DIR, exist_ok=True)
    open(manifest_path, "w", encoding="utf-8").write(json.dumps(manifest, indent=2) + "\n")
    print(f"\n[OK] Updated {manifest_path}")


if __name__ == "__main__":
    main()
