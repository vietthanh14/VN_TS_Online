import hashlib
import os
import re
import struct
import sys
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import lz4.block

OPENTSBOT_ROOT = "D:/BOT_TS/OpenTSBot"
if OPENTSBOT_ROOT not in sys.path:
    sys.path.insert(0, OPENTSBOT_ROOT)

from tools.l10n.build_l10n import compile_dat_with_catalog  # noqa: E402
from tools.l10n.dat_codec import TABLE_SCHEMAS, parse_file  # noqa: E402, F401

AES_KEY = b"1234567870541704"
AES_IV = b"7054170412345678"
LZ4_CHUNK_SIZE = 1048576  # 1 MB default in LZ4net LZ4Stream
HAS_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class BinReader:
    __slots__ = ("data", "pos", "n")

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.n = len(data)

    def read_fmt(self, fmt: str):
        sz = struct.calcsize(fmt)
        if self.pos + sz > self.n:
            raise EOFError(f"Read {fmt} past EOF ({self.pos}+{sz} > {self.n})")
        vals = struct.unpack_from(fmt, self.data, self.pos)
        self.pos += sz
        return vals[0] if len(vals) == 1 else vals

    def read_bytes(self, length: int) -> bytes:
        if self.pos + length > self.n:
            raise EOFError(f"Read {length}B past EOF ({self.pos}+{length} > {self.n})")
        out = self.data[self.pos : self.pos + length]
        self.pos += length
        return out

    def read_u16_str(self) -> str:
        blen = self.read_fmt("<H")
        return self.read_bytes(blen).decode("utf-16le", errors="strict")


def parse_textdata(raw: bytes):
    r = BinReader(raw)
    cnt = r.read_fmt("<i")
    recs = []
    for _ in range(cnt):
        key = r.read_fmt("<I")
        txt = r.read_u16_str()
        recs.append((key, b"", (txt,)))
    return cnt, r.pos == r.n, recs


def parse_talkdata(raw: bytes):
    r = BinReader(raw)
    cnt = r.read_fmt("<i")
    recs = []
    for _ in range(cnt):
        key = r.read_fmt("<H")
        txt = r.read_u16_str()
        recs.append((key, b"", (txt,)))
    return cnt, r.pos == r.n, recs


def parse_itemdata(raw: bytes):
    r = BinReader(raw)
    cnt = r.read_fmt("<i")
    recs = []
    mid_fmt = "<BHHHHHB i HBi BBBH 8i BBiiBBi BiH BH BH BH BBHi BBBBB BIBBB".replace(" ", "")
    mid_sz = struct.calcsize(mid_fmt)
    for _ in range(cnt):
        name = r.read_u16_str()
        mid = r.read_bytes(mid_sz)
        item_id = struct.unpack_from("<H", mid, 1)[0]
        desc = r.read_u16_str()
        recs.append((item_id, mid, (name, desc)))
    return cnt, r.pos == r.n, recs


def parse_npcdata(raw: bytes):
    r = BinReader(raw)
    cnt = r.read_fmt("<i")
    recs = []
    tail_fmt = "<BHHH 4i BBBB ii 6H BHB 3H HBHB HHHH HHHH BB".replace(" ", "")
    tail_sz = struct.calcsize(tail_fmt)
    for _ in range(cnt):
        name = r.read_u16_str()
        tail = r.read_bytes(tail_sz)
        npc_id = struct.unpack_from("<H", tail, 1)[0]
        recs.append((npc_id, tail, (name,)))
    return cnt, r.pos == r.n, recs


def parse_skilldata(raw: bytes):
    r = BinReader(raw)
    cnt = r.read_fmt("<i")
    recs = []
    mid_fmt = "<BHHBIBBBBBBBBBBBB HH BH BHH".replace(" ", "")
    mid_sz = struct.calcsize(mid_fmt)
    for _ in range(cnt):
        name = r.read_u16_str()
        mid = r.read_bytes(mid_sz)
        sk_id = struct.unpack_from("<H", mid, 1)[0]
        desc = r.read_u16_str()
        recs.append((sk_id, mid, (name, desc)))
    return cnt, r.pos == r.n, recs


def parse_markdata(raw: bytes):
    r = BinReader(raw)
    cnt = r.read_fmt("<i")
    recs = []
    mid_fmt = "<BHHB"
    mid_sz = struct.calcsize(mid_fmt)
    for _ in range(cnt):
        name = r.read_u16_str()
        mid = r.read_bytes(mid_sz)
        mk_id = struct.unpack_from("<H", mid, 1)[0]
        desc = r.read_u16_str()
        recs.append((mk_id, mid, (name, desc)))
    return cnt, r.pos == r.n, recs


def parse_markstepdata(raw: bytes):
    r = BinReader(raw)
    cnt = r.read_fmt("<i")
    recs = []
    cond_sz = 12 * 5
    tail_fmt = "<HHHBBBB"
    tail_sz = struct.calcsize(tail_fmt)
    for _ in range(cnt):
        mk_id = r.read_fmt("<H")
        step = r.read_fmt("<B")
        desc = r.read_u16_str()
        conds = r.read_bytes(cond_sz)
        end_guide = r.read_u16_str()
        tail = r.read_bytes(tail_sz)
        recs.append(((mk_id, step), conds + tail, (desc, end_guide)))
    return cnt, r.pos == r.n, recs


def parse_collectwarriordata(raw: bytes, has_shine: bool = False):
    r = BinReader(raw)
    cnt = r.read_fmt("<i")
    recs = []
    head_fmt = "<HHHI" + ("HH" * 5) + ("B" if has_shine else "")
    head_sz = struct.calcsize(head_fmt)
    for _ in range(cnt):
        head = r.read_bytes(head_sz)
        cid = struct.unpack_from("<H", head, 0)[0]
        story = r.read_u16_str()
        recs.append((cid, head, (story,)))
    return cnt, r.pos == r.n, recs


def parse_sceneskilldata(raw: bytes):
    r = BinReader(raw)
    cnt = r.read_fmt("<i")
    recs = []
    mid_fmt = "<HBHB"
    mid_sz = struct.calcsize(mid_fmt)
    tail_fmt = "<HHBBBBHh"
    tail_sz = struct.calcsize(tail_fmt)
    for _ in range(cnt):
        name = r.read_u16_str()
        mid = r.read_bytes(mid_sz)
        sid = struct.unpack_from("<H", mid, 0)[0]
        desc = r.read_u16_str()
        tail = r.read_bytes(tail_sz)
        recs.append((sid, mid + tail, (name, desc)))
    return cnt, r.pos == r.n, recs


def parse_battleroyaleseals(raw: bytes):
    r = BinReader(raw)
    cnt = r.read_fmt("<i")
    recs = []
    for _ in range(cnt):
        sid = r.read_fmt("<H")
        name = r.read_u16_str()
        q = r.read_bytes(1)
        desc = r.read_u16_str()
        recs.append((sid, q, (name, desc)))
    return cnt, r.pos == r.n, recs


BASENAME_TO_TABLE_ID = {schema.base_filename: tid for tid, schema in TABLE_SCHEMAS.items()}


def resolve_table_id(rel_path: str) -> str:
    name = os.path.basename(rel_path)
    if name.startswith("IOS_"):
        name = name[4:]
    if name not in BASENAME_TO_TABLE_ID:
        raise KeyError(f"No dat_codec table registered for {rel_path}")
    return BASENAME_TO_TABLE_ID[name]


def resolve_game_lang_cfg(game_id: str, game_cfg: dict, lang: str) -> dict:
    variants = game_cfg.get("lang_variants", {})
    if lang not in variants:
        raise KeyError(f"Language '{lang}' not configured for game '{game_id}'")
    variant = variants[lang]
    merged = dict(game_cfg)
    merged.update(variant)
    merged["game_id"] = game_id
    merged["lang"] = lang
    pkg_suffix = variant["pkg_suffix"]
    merged["manifest_replacements"] = {
        k: v.format(pkg_suffix=pkg_suffix)
        for k, v in game_cfg["manifest_replacements"].items()
    }
    old_b = merged["cdn_old_prefix"].encode("ascii")
    new_b = merged["cdn_new_prefix"].encode("ascii")
    assert len(old_b) == len(new_b), (
        f"{game_id}/{lang}: CDN prefix length mismatch ({len(old_b)} vs {len(new_b)})"
    )
    return merged


def validate_dat_pair(
    orig_path: str,
    out_path: str,
    rel_path: str,
    collect_warrior_has_shine: bool = False,
) -> dict:
    del collect_warrior_has_shine
    tid = resolve_table_id(rel_path)
    orig_parsed = parse_file(tid, orig_path)
    out_parsed = parse_file(tid, out_path)
    if orig_parsed.record_count != out_parsed.record_count:
        raise ValueError(
            f"{rel_path}: count mismatch ({orig_parsed.record_count} vs {out_parsed.record_count})"
        )
    id_diffs = 0
    bin_diffs = 0
    cjk_recs = 0
    for orec, vrec in zip(orig_parsed.records, out_parsed.records):
        if orec.key != vrec.key:
            id_diffs += 1
        if orec.chunks != vrec.chunks:
            bin_diffs += 1
        if any(HAS_CJK_RE.search(s) for s in vrec.strings.values()):
            cjk_recs += 1
    if id_diffs or bin_diffs:
        raise ValueError(f"{rel_path}: binary mismatch (id_diffs={id_diffs}, bin_diffs={bin_diffs})")
    return {
        "records": out_parsed.record_count,
        "remaining_cjk": cjk_recs,
        "size": os.path.getsize(out_path),
    }


def write_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def read_varint(buf: bytes, pos: int):
    result = 0
    shift = 0
    while True:
        if pos >= len(buf):
            return None, pos
        b = buf[pos]
        pos += 1
        result += (b & 0x7F) << shift
        shift += 7
        if not (b & 0x80):
            return result, pos


def lz4stream_encode(raw: bytes, chunk_size: int = LZ4_CHUNK_SIZE) -> bytes:
    out = bytearray()
    for off in range(0, len(raw), chunk_size):
        chunk = raw[off : off + chunk_size]
        comp = lz4.block.compress(chunk, mode="high_compression", store_size=False)
        if 0 < len(comp) < len(chunk):
            out.extend(write_varint(0x03))  # Compressed | HighCompression
            out.extend(write_varint(len(chunk)))
            out.extend(write_varint(len(comp)))
            out.extend(comp)
        else:
            out.extend(write_varint(0x02))  # HighCompression uncompressed
            out.extend(write_varint(len(chunk)))
            out.extend(chunk)
    return bytes(out)


def lz4stream_decode(comp_bytes: bytes) -> bytes:
    out = bytearray()
    pos = 0
    n = len(comp_bytes)
    while pos < n:
        flags, pos = read_varint(comp_bytes, pos)
        if flags is None:
            break
        is_comp = (flags & 0x01) != 0
        orig_len, pos = read_varint(comp_bytes, pos)
        comp_len, pos = read_varint(comp_bytes, pos) if is_comp else (orig_len, pos)
        block = comp_bytes[pos : pos + comp_len]
        pos += comp_len
        if len(block) != comp_len:
            raise ValueError(f"Truncated LZ4 block: {len(block)} != {comp_len}")
        if is_comp:
            out.extend(lz4.block.decompress(block, uncompressed_size=orig_len))
        else:
            out.extend(block)
    return bytes(out)


def aes_encrypt_lua(plain_utf8: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plain_utf8) + padder.finalize()
    cipher = Cipher(algorithms.AES(AES_KEY), modes.CBC(AES_IV))
    enc = cipher.encryptor()
    return enc.update(padded) + enc.finalize()


def aes_decrypt_lua(enc_bytes: bytes) -> bytes:
    cipher = Cipher(algorithms.AES(AES_KEY), modes.CBC(AES_IV))
    dec = cipher.decryptor()
    padded = dec.update(enc_bytes) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


PRELOAD_STRING_REPLACEMENTS_BY_LANG = {
    "vi": [
        (
            'Str_DownloadSize = "本次下載 : %.2f MB\\n解壓縮後 : %.2f MB\\n請注意自身網路流量及儲存空間"',
            'Str_DownloadSize = "Tải xuống lần này : %.2f MB\\nSau giải nén : %.2f MB\\nVui lòng chú ý lưu lượng mạng và dung lượng trống"',
        ),
        (
            'Str_DiskFull = "儲存空間不足，請檢查儲存空間並重新啟動遊戲"',
            'Str_DiskFull = "Không đủ dung lượng trống, vui lòng kiểm tra bộ nhớ và khởi động lại game"',
        ),
        (
            'Str_DownloadResources = "下載遊戲資源 : %.2f MB / %.2f MB";',
            'Str_DownloadResources = "Đang tải tài nguyên game : %.2f MB / %.2f MB";',
        ),
        (
            'Str_DecompressResources = "解壓縮遊戲資源 : %d / %d";',
            'Str_DecompressResources = "Đang giải nén tài nguyên game : %d / %d";',
        ),
        (
            'Str_DownloadDatas = "下載遊戲演出、檔案 : %d / %d";',
            'Str_DownloadDatas = "Đang tải dữ liệu hoạt ảnh, tệp tin : %d / %d";',
        ),
        (
            'Str_DownloadImages = "下載遊戲圖片、檔案 : %.2f MB / %.2f MB";',
            'Str_DownloadImages = "Đang tải hình ảnh, tệp tin : %.2f MB / %.2f MB";',
        ),
        (
            'Str_DecompressImages = "解壓縮遊戲圖片、檔案 : %d / %d";',
            'Str_DecompressImages = "Đang giải nén hình ảnh, tệp tin : %d / %d";',
        ),
        (
            'Str_LoadData = "載入資料";',
            'Str_LoadData = "Đang tải dữ liệu";',
        ),
        (
            'Str_LoadResource = "載入資源";',
            'Str_LoadResource = "Đang tải tài nguyên";',
        ),
        (
            'Str_NeedDownLoadResource = "後續遊戲內容需更新遊戲資源"',
            'Str_NeedDownLoadResource = "Nội dung tiếp theo cần cập nhật thêm tài nguyên game"',
        ),
    ],
    "th": [
        (
            'Str_DownloadSize = "本次下載 : %.2f MB\\n解壓縮後 : %.2f MB\\n請注意自身網路流量及儲存空間"',
            'Str_DownloadSize = "ขนาดดาวน์โหลด : %.2f MB\\nหลังแตกไฟล์ : %.2f MB\\nโปรดตรวจสอบอินเทอร์เน็ตและพื้นที่จัดเก็บ"',
        ),
        (
            'Str_DiskFull = "儲存空間不足，請檢查儲存空間並重新啟動遊戲"',
            'Str_DiskFull = "พื้นที่จัดเก็บไม่เพียงพอ กรุณาตรวจสอบพื้นที่และเปิดเกมใหม่อีกครั้ง"',
        ),
        (
            'Str_DownloadResources = "下載遊戲資源 : %.2f MB / %.2f MB";',
            'Str_DownloadResources = "กำลังดาวน์โหลดทรัพยากรเกม : %.2f MB / %.2f MB";',
        ),
        (
            'Str_DecompressResources = "解壓縮遊戲資源 : %d / %d";',
            'Str_DecompressResources = "กำลังแตกไฟล์ทรัพยากรเกม : %d / %d";',
        ),
        (
            'Str_DownloadDatas = "下載遊戲演出、檔案 : %d / %d";',
            'Str_DownloadDatas = "กำลังดาวน์โหลดข้อมูลและไฟล์เกม : %d / %d";',
        ),
        (
            'Str_DownloadImages = "下載遊戲圖片、檔案 : %.2f MB / %.2f MB";',
            'Str_DownloadImages = "กำลังดาวน์โหลดรูปภาพและไฟล์เกม : %.2f MB / %.2f MB";',
        ),
        (
            'Str_DecompressImages = "解壓縮遊戲圖片、檔案 : %d / %d";',
            'Str_DecompressImages = "กำลังแตกไฟล์รูปภาพและไฟล์เกม : %d / %d";',
        ),
        (
            'Str_LoadData = "載入資料";',
            'Str_LoadData = "กำลังโหลดข้อมูล";',
        ),
        (
            'Str_LoadResource = "載入資源";',
            'Str_LoadResource = "กำลังโหลดทรัพยากร";',
        ),
        (
            'Str_NeedDownLoadResource = "後續遊戲內容需更新遊戲資源"',
            'Str_NeedDownLoadResource = "เนื้อหาถัดไปจำเป็นต้องอัปเดตทรัพยากรเกมเพิ่มเติม"',
        ),
    ],
    "en": [
        (
            'Str_DownloadSize = "本次下載 : %.2f MB\\n解壓縮後 : %.2f MB\\n請注意自身網路流量及儲存空間"',
            'Str_DownloadSize = "Download size : %.2f MB\\nAfter extraction : %.2f MB\\nPlease check your network data and storage space"',
        ),
        (
            'Str_DiskFull = "儲存空間不足，請檢查儲存空間並重新啟動遊戲"',
            'Str_DiskFull = "Insufficient storage space, please check storage and restart the game"',
        ),
        (
            'Str_DownloadResources = "下載遊戲資源 : %.2f MB / %.2f MB";',
            'Str_DownloadResources = "Downloading game resources : %.2f MB / %.2f MB";',
        ),
        (
            'Str_DecompressResources = "解壓縮遊戲資源 : %d / %d";',
            'Str_DecompressResources = "Extracting game resources : %d / %d";',
        ),
        (
            'Str_DownloadDatas = "下載遊戲演出、檔案 : %d / %d";',
            'Str_DownloadDatas = "Downloading game scenes and files : %d / %d";',
        ),
        (
            'Str_DownloadImages = "下載遊戲圖片、檔案 : %.2f MB / %.2f MB";',
            'Str_DownloadImages = "Downloading game images and files : %.2f MB / %.2f MB";',
        ),
        (
            'Str_DecompressImages = "解壓縮遊戲圖片、檔案 : %d / %d";',
            'Str_DecompressImages = "Extracting game images and files : %d / %d";',
        ),
        (
            'Str_LoadData = "載入資料";',
            'Str_LoadData = "Loading data";',
        ),
        (
            'Str_LoadResource = "載入資源";',
            'Str_LoadResource = "Loading resources";',
        ),
        (
            'Str_NeedDownLoadResource = "後續遊戲內容需更新遊戲資源"',
            'Str_NeedDownLoadResource = "Upcoming game content requires updating game resources"',
        ),
    ],
}

PRELOAD_STRING_REPLACEMENTS = PRELOAD_STRING_REPLACEMENTS_BY_LANG["vi"]

ORIG_STRING_COUNT_LUA = """function string.Count(str)
  local len = #str;
  local left = len;
  local cnt = 0;
  local arr = { 0, 0xc0, 0xe0, 0xf0, 0xf8, 0xfc };

  while left ~= 0 do
    local tmp = string.byte(str, -left);
    local i = #arr;

    while arr[i] do
      if tmp >= arr[i] then
        left = left - i;
        break;
      end

      i = i - 1;
    end

    cnt = cnt + 1;
  end

  return cnt;
end"""

FIXED_STRING_COUNT_LUA = """function string.Count(str)
  if str == nil or str == "" then return 0; end
  local len = #str;
  local left = len;
  local cnt = 0;
  local arr = { 0, 0xc0, 0xe0, 0xf0, 0xf8, 0xfc };

  while left > 0 do
    local tmp = string.byte(str, -left);
    if tmp == nil then
      break;
    end
    local i = #arr;

    while arr[i] do
      if tmp >= arr[i] then
        left = left - i;
        break;
      end

      i = i - 1;
    end

    cnt = cnt + 1;
  end

  return cnt;
end"""

ORIG_STRING_SUB_LUA = (
    'function string.Sub(str, start, len)\n'
    '  local firstResult = "";\n'
    '  local strResult = "";\n'
    '  local maxLen = string.len(str);\n'
    '  start = start - 1;\n\n'
    '  --找到起始位置\n'
    '  local preSite = 1;\n\n'
    '  if start > 0 then\n'
    '    for i = 1, maxLen do\n'
    '      local s_dropping = string.byte(str, i);\n'
    '      if not s_dropping then\n'
    '        local s_str = string.sub(str, preSite, i - 1);\n\n'
    '        preSite = i + 1;\n'
    '        break;\n'
    '      end\n'
    '      \n'
    '      if s_dropping < 128 or (i + 1 - preSite) == 3 then\n'
    '        local s_str = string.sub(str, preSite, i);\n\n'
    '        preSite = i + 1;\n'
    '        firstResult = string.Concat(firstResult, s_str);\n\n'
    '        local curLen = string.Count(firstResult);\n'
    '        if curLen == start then\n'
    '          break;\n'
    '        end\n'
    '      end\n'
    '    end\n'
    '  end\n'
    '  \n'
    '  --截取字符串\n'
    '  preSite = string.len(firstResult) + 1;\n'
    '  local startC = preSite;\n'
    '  for i = startC, maxLen do\n'
    '    local s_dropping = string.byte(str, i);\n'
    '    if not s_dropping then\n'
    '      local s_str = string.sub(str, preSite, i - 1);\n\n'
    '      preSite = i;\n'
    '      strResult = string.Concat(strResult, s_str);\n\n'
    '      return strResult\n'
    '    end\n'
    '    \n'
    '    if s_dropping < 128 or (i + 1 - preSite) == 3 then\n'
    '      local s_str = string.sub(str, preSite, i)\n\n'
    '      preSite = i + 1;\n'
    '      strResult = string.Concat(strResult, s_str);\n\n'
    '      local curLen = string.Count(strResult);\n'
    '      if curLen == len then\n'
    '        return strResult;\n'
    '      end\n'
    '    end\n'
    '  end\n\n'
    '  return strResult;\n'
    'end'
)

FIXED_STRING_SUB_LUA = r"""function string.Sub(str, start, len)
  if str == nil or str == "" then return ""; end
  local initIndex = 1;
  if start == nil or start < 1 then start = 1; end
  local endIndex;
  if len == nil then
    endIndex = string.Count(str);
  else
    endIndex = start + len - initIndex;
  end

  if endIndex < start then return ""; end

  local result = {};
  local index = initIndex;
  for singleChar in string.gmatch(str, "([%z\1-\127\194-\244][\128-\191]*)") do
    if index > endIndex then
      break;
    end
    if index >= start then
      result[#result + 1] = singleChar;
    end
    index = index + 1;
  end
  return table.concat(result);
end"""

ORIG_STRING_GET_LENGTH_LUA = """function string.GetLength(s)
  --计算字符串宽度
  --可以计算出字符宽度，用于显示使用
  local lenInByte = #s;
  local width = 0;
  local i = 1;

  while i <= lenInByte do
    local curByte = string.byte(s, i);

    local byteCount = 1;
    if curByte > 0 and curByte <= 127 then
      --1字节字符
      byteCount = 1;
    elseif curByte >= 192 and curByte < 223 then
      --双字节字符
      byteCount = 2;
    elseif curByte >= 224 and curByte < 239 then
      --汉字
      byteCount = 2;  --原本是3  因為delphi一個中文字長度是2所以改2
    elseif curByte >= 240 and curByte <= 247 then
      --4字节字符
      byteCount = 4;
    end

    --重置下一字节的索引
    i = i + byteCount;

    --字符的个数（长度
    width = width + 1;
  end

  return width;
end"""

FIXED_STRING_GET_LENGTH_LUA = """function string.GetLength(s)
  if s == nil or s == "" then return 0; end
  if TextChecker ~= nil and TextChecker.GetLength ~= nil then
    return TextChecker.GetLength(s);
  end
  local lenInByte = #s;
  local width = 0;
  local i = 1;

  while i <= lenInByte do
    local curByte = string.byte(s, i);

    local byteCount = 1;
    if curByte > 0 and curByte <= 127 then
      byteCount = 1;
    elseif curByte >= 192 and curByte <= 223 then
      byteCount = 2;
    elseif curByte >= 224 and curByte <= 239 then
      byteCount = 2;
    elseif curByte >= 240 and curByte <= 247 then
      byteCount = 4;
    end

    i = i + byteCount;
    width = width + 1;
  end

  return width;
end"""

UTF8_LUA_FUNCTION_PATCHES = (
    ("string.Count", ORIG_STRING_COUNT_LUA, FIXED_STRING_COUNT_LUA),
    ("string.Sub", ORIG_STRING_SUB_LUA, FIXED_STRING_SUB_LUA),
    ("string.GetLength", ORIG_STRING_GET_LENGTH_LUA, FIXED_STRING_GET_LENGTH_LUA),
)


def translate_common_string_lua(src_utf8: bytes, lang: str = "vi") -> bytes:
    replacements = PRELOAD_STRING_REPLACEMENTS_BY_LANG.get(lang)
    if replacements is None:
        raise ValueError(f"Unsupported language for string.lua: {lang}")
    raw_text = src_utf8.decode("utf-8")
    has_crlf = "\r\n" in raw_text
    text = raw_text.replace("\r\n", "\n")
    for old, new in replacements:
        assert old in text, f"Missing expected preload string in string.lua: {old}"
        text = text.replace(old, new, 1)
    for fn_name, old_block, new_block in UTF8_LUA_FUNCTION_PATCHES:
        hits = text.count(old_block)
        assert hits == 1, f"Expected 1 occurrence of {fn_name} in string.lua, got {hits}"
        text = text.replace(old_block, new_block, 1)
    expected_gmatch = r'string.gmatch(str, "([%z\1-\127\194-\244][\128-\191]*)")'
    assert expected_gmatch in text, "UTF-8 gmatch pattern missing or escaped improperly"
    if has_crlf:
        text = text.replace("\n", "\r\n")
    plain = text.encode("utf-8")
    enc = aes_encrypt_lua(plain)
    assert aes_decrypt_lua(enc) == plain
    return enc


def md5_upper(data: bytes) -> str:
    return hashlib.md5(data).hexdigest().upper()


def sha256_lower(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()
