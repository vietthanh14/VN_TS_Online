package vn.ts;

import android.content.Context;
import android.util.Log;

import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Locale;
import java.util.Properties;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

public final class VnCdnProxy {
    private static final String TAG = "VnCdnProxy";
    private static final AtomicBoolean STARTED = new AtomicBoolean(false);
    private static final Object OTA_LOCK = new Object();
    private static final long OTA_RETRY_COOLDOWN_MS = 60_000L;
    private static final ConcurrentHashMap<String, Boolean> OTA_CHECKED = new ConcurrentHashMap<>();
    private static final ConcurrentHashMap<String, Long> OTA_LAST_FAIL_MS = new ConcurrentHashMap<>();
    private static final ConcurrentHashMap<String, OverrideMeta> META_CACHE = new ConcurrentHashMap<>();

    private static Context appContext;
    private static String gameId;
    private static String lang;
    private static int port;
    private static String prefix;
    private static String upstreamBase;
    private static String bundledDataVer;
    private static int bundledRevision;
    private static String bundledZipSha256;
    private static String otaManifestUrl;

    private static File externalManualDir;
    private static File externalOtaDir;
    private static File externalOtaLangDir;

    private static final class OverrideMeta {
        final String md5Upper;
        final long size;
        final String sourceTag;

        OverrideMeta(String md5Upper, long size, String sourceTag) {
            this.md5Upper = md5Upper;
            this.size = size;
            this.sourceTag = sourceTag;
        }
    }

    private VnCdnProxy() {
    }

    public static void start(Context ctx) {
        if (!STARTED.compareAndSet(false, true)) {
            return;
        }
        appContext = ctx.getApplicationContext();
        loadConfig();

        File extFiles = appContext.getExternalFilesDir(null);
        externalManualDir = (extFiles != null) ? new File(extFiles, "VNData") : null;
        externalOtaDir = (extFiles != null) ? new File(extFiles, "VNData_OTA") : null;
        externalOtaLangDir = (externalOtaDir != null) ? new File(externalOtaDir, lang) : null;

        final ExecutorService pool = Executors.newFixedThreadPool(8);
        Thread acceptThread = new Thread(() -> {
            try (ServerSocket server = new ServerSocket(port, 50, InetAddress.getByName("127.0.0.1"))) {
                server.setReuseAddress(true);
                Log.i(TAG, "Listening [" + gameId + "/" + lang + "] on http://127.0.0.1:" + port + prefix
                        + " (bundled_data_ver=" + bundledDataVer + ", rev=" + bundledRevision + ")");
                while (true) {
                    final Socket sock = server.accept();
                    pool.execute(() -> handleClient(sock));
                }
            } catch (Throwable t) {
                Log.e(TAG, "Proxy server error", t);
            }
        }, "VnCdnProxy-Accept");
        acceptThread.setDaemon(true);
        acceptThread.start();
    }

    private static void loadConfig() {
        Properties props = new Properties();
        try (InputStream is = appContext.getAssets().open("VNData/proxy_config.properties")) {
            props.load(is);
        } catch (IOException e) {
            throw new IllegalStateException("Missing assets/VNData/proxy_config.properties", e);
        }
        gameId = props.getProperty("game_id", "tsm_tw").trim();
        lang = props.getProperty("lang", "vi").trim().toLowerCase(Locale.ROOT);
        if (lang.isEmpty()) {
            lang = "vi";
        }
        port = Integer.parseInt(props.getProperty("port", "18614").trim());
        prefix = props.getProperty("prefix", "/tsr_vn_cdn/tsr/").trim();
        upstreamBase = props.getProperty("upstream", "https://tsrtwftp.chinesegamer.net/tsr/").trim();
        bundledDataVer = props.getProperty("bundled_data_ver", "").trim();
        bundledRevision = Integer.parseInt(props.getProperty("bundled_revision", "1").trim());
        bundledZipSha256 = props.getProperty("bundled_zip_sha256", "").trim().toLowerCase(Locale.ROOT);
        otaManifestUrl = props.getProperty("ota_manifest_url", "").trim();
    }

    private static void handleClient(Socket sock) {
        try (Socket s = sock) {
            s.setSoTimeout(30000);
            InputStream rawIn = new BufferedInputStream(s.getInputStream(), 8192);
            OutputStream rawOut = s.getOutputStream();

            String requestLine = readAsciiLine(rawIn);
            if (requestLine == null || requestLine.isEmpty()) {
                return;
            }
            while (true) {
                String line = readAsciiLine(rawIn);
                if (line == null || line.isEmpty()) {
                    break;
                }
            }

            String[] parts = requestLine.split(" ");
            if (parts.length < 2) {
                sendSimple(rawOut, 400, "Bad Request", "text/plain", new byte[0], false);
                return;
            }
            String method = parts[0].toUpperCase(Locale.ROOT);
            boolean headOnly = "HEAD".equals(method);
            if (!"GET".equals(method) && !headOnly) {
                sendSimple(rawOut, 405, "Method Not Allowed", "text/plain", new byte[0], headOnly);
                return;
            }

            String reqTarget = parts[1];
            String relWithQuery;
            int prefixIdx = reqTarget.indexOf(prefix);
            if (prefixIdx >= 0) {
                relWithQuery = reqTarget.substring(prefixIdx + prefix.length());
            } else if (reqTarget.startsWith("/")) {
                relWithQuery = reqTarget.substring(1);
            } else {
                relWithQuery = reqTarget;
            }

            int qIdx = relWithQuery.indexOf('?');
            String cleanRel = (qIdx >= 0) ? relWithQuery.substring(0, qIdx) : relWithQuery;
            if (cleanRel.contains("..")) {
                sendSimple(rawOut, 403, "Forbidden", "text/plain", new byte[0], headOnly);
                return;
            }

            String reqDataVer = extractDataVer(cleanRel);

            // 1. Manifest rewrites (trigger one-time OTA check per dataVer before manifest rewrite)
            if (cleanRel.endsWith("/ResourcesPacked/Data.dat") || "ResourcesPacked/Data.dat".equals(cleanRel)) {
                maybeUpdateOta(reqDataVer);
                byte[] body = rewriteDataManifest(reqDataVer, relWithQuery);
                sendSimple(rawOut, 200, "OK", "text/plain; charset=utf-8", body, headOnly);
                return;
            }
            if (cleanRel.endsWith("/ResourcesPacked/CompreseData.dat") || "ResourcesPacked/CompreseData.dat".equals(cleanRel)) {
                maybeUpdateOta(reqDataVer);
                byte[] body = rewriteCompreseManifest(reqDataVer, relWithQuery);
                sendSimple(rawOut, 200, "OK", "text/plain; charset=utf-8", body, headOnly);
                return;
            }
            if (cleanRel.endsWith("/LuaScripts/LuaScripts.dat") || "LuaScripts/LuaScripts.dat".equals(cleanRel)) {
                maybeUpdateOta(reqDataVer);
                byte[] body = rewriteLuaManifest(reqDataVer, relWithQuery);
                sendSimple(rawOut, 200, "OK", "text/plain; charset=utf-8", body, headOnly);
                return;
            }

            // 2. Direct override files (version-guarded)
            String overrideKey = mapDirectOverrideKey(cleanRel);
            if (overrideKey != null && hasOverride(reqDataVer, overrideKey)) {
                serveOverride(rawOut, reqDataVer, overrideKey, headOnly);
                return;
            }

            // 3. Transparent HTTPS passthrough
            proxyUpstream(rawOut, relWithQuery, method, headOnly);
        } catch (Throwable t) {
            Log.w(TAG, "Client handling error: " + t.getMessage());
        }
    }

    private static String extractDataVer(String cleanRel) {
        int slash = cleanRel.indexOf('/');
        if (slash <= 0) {
            return "";
        }
        return cleanRel.substring(0, slash);
    }

    private static String mapDirectOverrideKey(String cleanRel) {
        int rpIdx = cleanRel.indexOf("ResourcesPacked/");
        if (rpIdx >= 0) {
            return cleanRel.substring(rpIdx + "ResourcesPacked/".length());
        }
        int lsIdx = cleanRel.indexOf("LuaScripts/");
        if (lsIdx >= 0) {
            return "LuaScripts/" + cleanRel.substring(lsIdx + "LuaScripts/".length());
        }
        return null;
    }

    // ---- OTA Auto-Update (GitHub Releases) ----

    private static void maybeUpdateOta(String reqDataVer) {
        if (reqDataVer == null || reqDataVer.isEmpty() || otaManifestUrl == null || otaManifestUrl.isEmpty()) {
            return;
        }
        synchronized (OTA_LOCK) {
            if (Boolean.TRUE.equals(OTA_CHECKED.get(reqDataVer))) {
                return;
            }
            Long lastFail = OTA_LAST_FAIL_MS.get(reqDataVer);
            if (lastFail != null && (System.currentTimeMillis() - lastFail) < OTA_RETRY_COOLDOWN_MS) {
                return;
            }
            try {
                String sep = otaManifestUrl.contains("?") ? "&" : "?";
                String manifestReqUrl = otaManifestUrl + sep + "t=" + System.currentTimeMillis();
                byte[] manifestBytes = downloadWithRedirects(manifestReqUrl, 4000, 6000, true);
                JSONObject root = new JSONObject(new String(manifestBytes, StandardCharsets.UTF_8));
                JSONObject gameObj = root.optJSONObject(gameId);
                if (gameObj == null) {
                    Log.i(TAG, "OTA manifest has no entry for " + gameId);
                    OTA_CHECKED.put(reqDataVer, Boolean.TRUE);
                    return;
                }
                JSONObject targetObj = null;
                JSONObject langsObj = gameObj.optJSONObject("languages");
                if (langsObj != null) {
                    targetObj = langsObj.optJSONObject(lang);
                }
                if (targetObj == null && "vi".equals(lang)) {
                    targetObj = gameObj;
                }
                if (targetObj == null) {
                    Log.i(TAG, "OTA manifest has no entry for " + gameId + "/" + lang);
                    OTA_CHECKED.put(reqDataVer, Boolean.TRUE);
                    return;
                }

                String remoteVer = targetObj.optString("data_ver", "").trim();
                int remoteRev = targetObj.optInt("revision", 0);
                String zipUrl = targetObj.optString("zip_url", "").trim();
                String zipSha256 = targetObj.optString("zip_sha256", "").trim().toLowerCase(Locale.ROOT);

                if (!reqDataVer.equals(remoteVer) || zipUrl.isEmpty() || zipSha256.length() != 64) {
                    Log.i(TAG, "OTA skip [" + gameId + "/" + lang + "]: reqVer=" + reqDataVer
                            + " remoteVer=" + remoteVer + " rev=" + remoteRev);
                    OTA_CHECKED.put(reqDataVer, Boolean.TRUE);
                    return;
                }
                int currentRev = getActiveRevisionForVersion(reqDataVer);
                String currentSha256 = getActiveSha256ForVersion(reqDataVer);
                boolean sameRevHashChanged = (remoteRev == currentRev)
                        && !currentSha256.isEmpty()
                        && !zipSha256.equals(currentSha256);
                if (remoteRev < currentRev || (remoteRev == currentRev && !sameRevHashChanged)) {
                    Log.i(TAG, "OTA up-to-date [" + gameId + "/" + lang + " " + reqDataVer + "] rev=" + currentRev);
                    OTA_CHECKED.put(reqDataVer, Boolean.TRUE);
                    return;
                }
                if (externalOtaLangDir == null) {
                    OTA_LAST_FAIL_MS.put(reqDataVer, System.currentTimeMillis());
                    return;
                }

                Log.i(TAG, "OTA updating [" + gameId + "/" + lang + " " + reqDataVer
                        + "] rev " + currentRev + " -> " + remoteRev);
                String zipSep = zipUrl.contains("?") ? "&" : "?";
                String zipReqUrl = zipUrl + zipSep + "t=" + System.currentTimeMillis();
                byte[] zipBytes = downloadWithRedirects(zipReqUrl, 5000, 30000, true);
                String actualSha256 = sha256Hex(zipBytes);
                if (!actualSha256.equals(zipSha256)) {
                    Log.w(TAG, "OTA SHA-256 mismatch: expected=" + zipSha256 + " actual=" + actualSha256);
                    OTA_LAST_FAIL_MS.put(reqDataVer, System.currentTimeMillis());
                    return;
                }

                File tmpDir = new File(externalOtaLangDir, reqDataVer + ".tmp");
                File targetDir = new File(externalOtaLangDir, reqDataVer);
                deleteRecursive(tmpDir);
                if (!tmpDir.mkdirs() && !tmpDir.isDirectory()) {
                    Log.w(TAG, "OTA failed to create tmpDir: " + tmpDir);
                    OTA_LAST_FAIL_MS.put(reqDataVer, System.currentTimeMillis());
                    return;
                }
                unzipSafe(zipBytes, tmpDir);
                try (FileOutputStream fos = new FileOutputStream(new File(tmpDir, "revision.txt"))) {
                    fos.write(Integer.toString(remoteRev).getBytes(StandardCharsets.UTF_8));
                }
                try (FileOutputStream fos = new FileOutputStream(new File(tmpDir, "sha256.txt"))) {
                    fos.write(zipSha256.getBytes(StandardCharsets.UTF_8));
                }
                deleteRecursive(targetDir);
                if (!tmpDir.renameTo(targetDir)) {
                    Log.w(TAG, "OTA failed to rename tmpDir -> targetDir");
                    deleteRecursive(tmpDir);
                    OTA_LAST_FAIL_MS.put(reqDataVer, System.currentTimeMillis());
                    return;
                }
                pruneOldOtaVersions(externalOtaLangDir, reqDataVer);
                META_CACHE.clear();
                OTA_LAST_FAIL_MS.remove(reqDataVer);
                OTA_CHECKED.put(reqDataVer, Boolean.TRUE);
                Log.i(TAG, "OTA installed [" + gameId + "/" + lang + " " + reqDataVer + "] rev=" + remoteRev);
            } catch (Exception e) {
                OTA_LAST_FAIL_MS.put(reqDataVer, System.currentTimeMillis());
                Log.i(TAG, "OTA check skipped (" + e.getClass().getSimpleName() + ": " + e.getMessage() + ")");
            }
        }
    }

    private static int getActiveRevisionForVersion(String dataVer) {
        if (externalOtaLangDir != null) {
            File revFile = new File(new File(externalOtaLangDir, dataVer), "revision.txt");
            if (revFile.isFile()) {
                try {
                    String s = readFileText(revFile);
                    return Integer.parseInt(s.trim());
                } catch (Exception ignored) {
                }
            }
        }
        if (dataVer.equals(bundledDataVer)) {
            return bundledRevision;
        }
        return 0;
    }

    private static String getActiveSha256ForVersion(String dataVer) {
        if (externalOtaLangDir != null) {
            File shaFile = new File(new File(externalOtaLangDir, dataVer), "sha256.txt");
            if (shaFile.isFile()) {
                try {
                    return readFileText(shaFile).trim().toLowerCase(Locale.ROOT);
                } catch (Exception ignored) {
                }
            }
        }
        if (dataVer.equals(bundledDataVer)) {
            return bundledZipSha256 != null ? bundledZipSha256 : "";
        }
        return "";
    }

    private static void pruneOldOtaVersions(File langDir, String keepDataVer) {
        if (langDir == null || !langDir.isDirectory()) {
            return;
        }
        File[] children = langDir.listFiles();
        if (children == null) {
            return;
        }
        for (File child : children) {
            String name = child.getName();
            if (!keepDataVer.equals(name)) {
                deleteRecursive(child);
            }
        }
    }

    private static byte[] downloadWithRedirects(String urlStr, int connectTimeoutMs, int readTimeoutMs) throws IOException {
        return downloadWithRedirects(urlStr, connectTimeoutMs, readTimeoutMs, false);
    }

    private static byte[] downloadWithRedirects(
            String urlStr, int connectTimeoutMs, int readTimeoutMs, boolean noCache) throws IOException {
        String current = urlStr;
        for (int hop = 0; hop < 6; hop++) {
            HttpURLConnection conn = (HttpURLConnection) new URL(current).openConnection();
            conn.setConnectTimeout(connectTimeoutMs);
            conn.setReadTimeout(readTimeoutMs);
            conn.setRequestMethod("GET");
            conn.setInstanceFollowRedirects(false);
            if (noCache) {
                conn.setUseCaches(false);
                conn.setRequestProperty("Cache-Control", "no-cache, no-store, must-revalidate");
                conn.setRequestProperty("Pragma", "no-cache");
            }
            try {
                int code = conn.getResponseCode();
                if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                    String loc = conn.getHeaderField("Location");
                    if (loc == null || loc.isEmpty()) {
                        throw new IOException("Redirect without Location from " + current);
                    }
                    current = new URL(new URL(current), loc).toString();
                    continue;
                }
                if (code < 200 || code >= 300) {
                    throw new IOException("HTTP " + code + " for " + current);
                }
                try (InputStream is = conn.getInputStream()) {
                    ByteArrayOutputStream baos = new ByteArrayOutputStream();
                    byte[] buf = new byte[32768];
                    int n;
                    while ((n = is.read(buf)) > 0) {
                        baos.write(buf, 0, n);
                    }
                    return baos.toByteArray();
                }
            } finally {
                conn.disconnect();
            }
        }
        throw new IOException("Too many redirects for " + urlStr);
    }

    private static void unzipSafe(byte[] zipBytes, File destDir) throws IOException {
        String canonicalBase = destDir.getCanonicalPath() + File.separator;
        try (ZipInputStream zis = new ZipInputStream(new java.io.ByteArrayInputStream(zipBytes))) {
            ZipEntry entry;
            byte[] buf = new byte[32768];
            while ((entry = zis.getNextEntry()) != null) {
                String name = entry.getName();
                if (name == null || name.isEmpty() || name.contains("..")) {
                    throw new IOException("Unsafe zip entry: " + name);
                }
                File outFile = new File(destDir, name);
                String canonicalOut = outFile.getCanonicalPath();
                if (!canonicalOut.startsWith(canonicalBase)) {
                    throw new IOException("Zip slip detected: " + name);
                }
                if (entry.isDirectory()) {
                    if (!outFile.mkdirs() && !outFile.isDirectory()) {
                        throw new IOException("mkdirs failed: " + outFile);
                    }
                } else {
                    File parent = outFile.getParentFile();
                    if (parent != null && !parent.exists() && !parent.mkdirs()) {
                        throw new IOException("mkdirs failed: " + parent);
                    }
                    try (FileOutputStream fos = new FileOutputStream(outFile)) {
                        int n;
                        while ((n = zis.read(buf)) > 0) {
                            fos.write(buf, 0, n);
                        }
                    }
                }
                zis.closeEntry();
            }
        }
    }

    private static void deleteRecursive(File f) {
        if (f == null || !f.exists()) {
            return;
        }
        if (f.isDirectory()) {
            File[] children = f.listFiles();
            if (children != null) {
                for (File c : children) {
                    deleteRecursive(c);
                }
            }
        }
        f.delete();
    }

    private static String sha256Hex(byte[] data) throws Exception {
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        byte[] digest = md.digest(data);
        StringBuilder sb = new StringBuilder(64);
        for (byte b : digest) {
            sb.append(Character.forDigit((b >>> 4) & 0xF, 16));
            sb.append(Character.forDigit(b & 0xF, 16));
        }
        return sb.toString();
    }

    private static String readFileText(File f) throws IOException {
        try (FileInputStream fis = new FileInputStream(f)) {
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            byte[] buf = new byte[1024];
            int n;
            while ((n = fis.read(buf)) > 0) {
                baos.write(buf, 0, n);
            }
            return new String(baos.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    // ---- Version-Guarded Override Resolution ----

    private static File getManualFile(String reqDataVer, String key) {
        if (externalManualDir == null || reqDataVer == null || reqDataVer.isEmpty()) {
            return null;
        }
        File verFile = new File(new File(externalManualDir, reqDataVer), key);
        if (verFile.isFile() && verFile.canRead()) {
            return verFile;
        }
        File verMarker = new File(externalManualDir, "version.txt");
        if (verMarker.isFile()) {
            try {
                if (reqDataVer.equals(readFileText(verMarker).trim())) {
                    File flat = new File(externalManualDir, key);
                    if (flat.isFile() && flat.canRead()) {
                        return flat;
                    }
                }
            } catch (IOException ignored) {
            }
        }
        return null;
    }

    private static File getOtaFile(String reqDataVer, String key) {
        if (externalOtaLangDir == null || reqDataVer == null || reqDataVer.isEmpty()) {
            return null;
        }
        File verDir = new File(externalOtaLangDir, reqDataVer);
        if (!new File(verDir, "revision.txt").isFile()) {
            return null;
        }
        File f = new File(verDir, key);
        return (f.isFile() && f.canRead()) ? f : null;
    }

    private static boolean isBundledAllowed(String reqDataVer) {
        return reqDataVer != null && !reqDataVer.isEmpty() && reqDataVer.equals(bundledDataVer);
    }

    private static boolean hasAssetOverride(String key) {
        try (InputStream is = appContext.getAssets().open("VNData/" + key)) {
            return is != null;
        } catch (IOException e) {
            return false;
        }
    }

    private static boolean hasOverride(String reqDataVer, String key) {
        if (getManualFile(reqDataVer, key) != null) {
            return true;
        }
        if (getOtaFile(reqDataVer, key) != null) {
            return true;
        }
        return isBundledAllowed(reqDataVer) && hasAssetOverride(key);
    }

    private static String computeSourceTag(String reqDataVer, String key) {
        File mf = getManualFile(reqDataVer, key);
        if (mf != null) {
            return "M:" + mf.lastModified() + ":" + mf.length();
        }
        File of = getOtaFile(reqDataVer, key);
        if (of != null) {
            return "O:" + of.lastModified() + ":" + of.length();
        }
        if (isBundledAllowed(reqDataVer)) {
            return "B:" + bundledDataVer + ":" + bundledRevision;
        }
        return "NONE";
    }

    private static InputStream openOverride(String reqDataVer, String key) throws IOException {
        File mf = getManualFile(reqDataVer, key);
        if (mf != null) {
            return new FileInputStream(mf);
        }
        File of = getOtaFile(reqDataVer, key);
        if (of != null) {
            return new FileInputStream(of);
        }
        if (isBundledAllowed(reqDataVer)) {
            return appContext.getAssets().open("VNData/" + key);
        }
        throw new IOException("No override for " + reqDataVer + "/" + key);
    }

    private static OverrideMeta getOverrideMeta(String reqDataVer, String key) {
        String sourceTag = computeSourceTag(reqDataVer, key);
        if ("NONE".equals(sourceTag)) {
            return null;
        }
        String cacheKey = reqDataVer + "|" + key;
        OverrideMeta cached = META_CACHE.get(cacheKey);
        if (cached != null && sourceTag.equals(cached.sourceTag)) {
            return cached;
        }
        try (InputStream is = openOverride(reqDataVer, key)) {
            MessageDigest md = MessageDigest.getInstance("MD5");
            byte[] buf = new byte[65536];
            long total = 0;
            int n;
            while ((n = is.read(buf)) > 0) {
                md.update(buf, 0, n);
                total += n;
            }
            byte[] digest = md.digest();
            StringBuilder sb = new StringBuilder(32);
            for (byte b : digest) {
                sb.append(Character.forDigit((b >>> 4) & 0xF, 16));
                sb.append(Character.forDigit(b & 0xF, 16));
            }
            OverrideMeta meta = new OverrideMeta(sb.toString().toUpperCase(Locale.ROOT), total, sourceTag);
            META_CACHE.put(cacheKey, meta);
            return meta;
        } catch (Exception e) {
            return null;
        }
    }

    private static String readOverrideText(String reqDataVer, String key) {
        try (InputStream is = openOverride(reqDataVer, key)) {
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = is.read(buf)) > 0) {
                baos.write(buf, 0, n);
            }
            return new String(baos.toByteArray(), StandardCharsets.UTF_8).trim();
        } catch (IOException e) {
            return null;
        }
    }

    // ---- Manifest Rewrites ----

    private static byte[] rewriteDataManifest(String reqDataVer, String relWithQuery) throws IOException {
        String raw = fetchUpstreamText(relWithQuery);
        String[] lines = raw.split("\n");
        StringBuilder sb = new StringBuilder(raw.length() + 512);
        int patched = 0;
        for (String line : lines) {
            String trimmed = line.replace("\r", "");
            if (trimmed.isEmpty()) {
                continue;
            }
            String[] cols = trimmed.split("\\|");
            if (cols.length >= 3) {
                String path = cols[0].trim();
                OverrideMeta meta = hasOverride(reqDataVer, path) ? getOverrideMeta(reqDataVer, path) : null;
                if (meta != null) {
                    sb.append(path).append('|').append(meta.md5Upper).append('|').append(meta.size).append('\n');
                    patched++;
                    continue;
                }
            }
            sb.append(trimmed).append('\n');
        }
        Log.i(TAG, "Rewrote Data.dat [" + reqDataVer + "]: patched=" + patched);
        return sb.toString().getBytes(StandardCharsets.UTF_8);
    }

    private static byte[] rewriteCompreseManifest(String reqDataVer, String relWithQuery) throws IOException {
        String raw = fetchUpstreamText(relWithQuery);
        String[] lines = raw.split("\n");
        StringBuilder sb = new StringBuilder(raw.length() + 256);
        int patched = 0;
        for (String line : lines) {
            String trimmed = line.replace("\r", "");
            if (trimmed.isEmpty()) {
                continue;
            }
            String[] cols = trimmed.split("\\|");
            if (cols.length >= 4) {
                String path = cols[0].trim();
                String lz4Key = path + ".lz4";
                String metaKey = path + ".meta";
                if (hasOverride(reqDataVer, lz4Key)) {
                    OverrideMeta lz4Meta = getOverrideMeta(reqDataVer, lz4Key);
                    OverrideMeta rawMeta = hasOverride(reqDataVer, path) ? getOverrideMeta(reqDataVer, path) : null;
                    String uncompMd5 = null;
                    String uncompSize = null;
                    if (rawMeta != null) {
                        uncompMd5 = rawMeta.md5Upper;
                        uncompSize = Long.toString(rawMeta.size);
                    } else if (hasOverride(reqDataVer, metaKey)) {
                        String metaTxt = readOverrideText(reqDataVer, metaKey);
                        if (metaTxt != null) {
                            String[] mp = metaTxt.split("\\|");
                            if (mp.length >= 2) {
                                uncompMd5 = mp[0].trim().toUpperCase(Locale.ROOT);
                                uncompSize = mp[1].trim();
                            }
                        }
                    }
                    if (lz4Meta != null && uncompMd5 != null && uncompSize != null) {
                        sb.append(path).append('|').append(uncompMd5).append('|')
                                .append(uncompSize).append('|').append(lz4Meta.size).append('\n');
                        patched++;
                        continue;
                    }
                }
            }
            sb.append(trimmed).append('\n');
        }
        Log.i(TAG, "Rewrote CompreseData.dat [" + reqDataVer + "]: patched=" + patched);
        return sb.toString().getBytes(StandardCharsets.UTF_8);
    }

    private static byte[] rewriteLuaManifest(String reqDataVer, String relWithQuery) throws IOException {
        String raw = fetchUpstreamText(relWithQuery);
        String[] lines = raw.split("\n");
        StringBuilder sb = new StringBuilder(raw.length() + 256);
        int patched = 0;
        for (String line : lines) {
            String trimmed = line.replace("\r", "");
            if (trimmed.isEmpty()) {
                continue;
            }
            String[] cols = trimmed.split("\\|");
            if (cols.length >= 2) {
                String path = cols[0].trim();
                String key = "LuaScripts/" + path;
                OverrideMeta meta = hasOverride(reqDataVer, key) ? getOverrideMeta(reqDataVer, key) : null;
                if (meta != null) {
                    sb.append(path).append('|').append(meta.md5Upper);
                    if (cols.length >= 3) {
                        sb.append('|').append(meta.size);
                    }
                    sb.append('\n');
                    patched++;
                    continue;
                }
            }
            sb.append(trimmed).append('\n');
        }
        Log.i(TAG, "Rewrote LuaScripts.dat [" + reqDataVer + "]: patched=" + patched);
        return sb.toString().getBytes(StandardCharsets.UTF_8);
    }

    private static void serveOverride(OutputStream out, String reqDataVer, String key, boolean headOnly) throws IOException {
        OverrideMeta meta = getOverrideMeta(reqDataVer, key);
        if (meta == null) {
            sendSimple(out, 404, "Not Found", "text/plain", new byte[0], headOnly);
            return;
        }
        Log.i(TAG, "Serving VN override [" + reqDataVer + "]: " + key + " (" + meta.size + " bytes)");
        String hdr = "HTTP/1.1 200 OK\r\n"
                + "Content-Type: application/octet-stream\r\n"
                + "Content-Length: " + meta.size + "\r\n"
                + "Connection: close\r\n\r\n";
        out.write(hdr.getBytes(StandardCharsets.ISO_8859_1));
        if (!headOnly) {
            try (InputStream is = openOverride(reqDataVer, key)) {
                byte[] buf = new byte[65536];
                int n;
                while ((n = is.read(buf)) > 0) {
                    out.write(buf, 0, n);
                }
            }
        }
        out.flush();
    }

    private static String fetchUpstreamText(String relWithQuery) throws IOException {
        HttpURLConnection conn = (HttpURLConnection) new URL(upstreamBase + relWithQuery).openConnection();
        conn.setConnectTimeout(15000);
        conn.setReadTimeout(30000);
        conn.setRequestMethod("GET");
        int code = conn.getResponseCode();
        if (code < 200 || code >= 300) {
            conn.disconnect();
            throw new IOException("Upstream HTTP " + code + " for " + relWithQuery);
        }
        try (InputStream is = conn.getInputStream()) {
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            byte[] buf = new byte[16384];
            int n;
            while ((n = is.read(buf)) > 0) {
                baos.write(buf, 0, n);
            }
            return new String(baos.toByteArray(), StandardCharsets.UTF_8);
        } finally {
            conn.disconnect();
        }
    }

    private static void proxyUpstream(OutputStream out, String relWithQuery, String method, boolean headOnly) throws IOException {
        HttpURLConnection conn = (HttpURLConnection) new URL(upstreamBase + relWithQuery).openConnection();
        conn.setConnectTimeout(15000);
        conn.setReadTimeout(30000);
        conn.setRequestMethod(method);
        conn.setInstanceFollowRedirects(true);
        try {
            int code = conn.getResponseCode();
            String msg = conn.getResponseMessage();
            if (msg == null || msg.isEmpty()) {
                msg = "OK";
            }
            String ctype = conn.getContentType();
            if (ctype == null || ctype.isEmpty()) {
                ctype = "application/octet-stream";
            }
            long clen = conn.getContentLengthLong();
            InputStream bodyStream = (code >= 400) ? conn.getErrorStream() : conn.getInputStream();

            if (headOnly) {
                StringBuilder hdr = new StringBuilder();
                hdr.append("HTTP/1.1 ").append(code).append(' ').append(msg).append("\r\n");
                hdr.append("Content-Type: ").append(ctype).append("\r\n");
                if (clen >= 0) {
                    hdr.append("Content-Length: ").append(clen).append("\r\n");
                }
                hdr.append("Connection: close\r\n\r\n");
                out.write(hdr.toString().getBytes(StandardCharsets.ISO_8859_1));
                out.flush();
                return;
            }

            if (clen >= 0) {
                String hdr = "HTTP/1.1 " + code + " " + msg + "\r\n"
                        + "Content-Type: " + ctype + "\r\n"
                        + "Content-Length: " + clen + "\r\n"
                        + "Connection: close\r\n\r\n";
                out.write(hdr.getBytes(StandardCharsets.ISO_8859_1));
                if (bodyStream != null) {
                    try (InputStream is = bodyStream) {
                        byte[] buf = new byte[65536];
                        int n;
                        while ((n = is.read(buf)) > 0) {
                            out.write(buf, 0, n);
                        }
                    }
                }
                out.flush();
            } else {
                ByteArrayOutputStream baos = new ByteArrayOutputStream();
                if (bodyStream != null) {
                    try (InputStream is = bodyStream) {
                        byte[] buf = new byte[16384];
                        int n;
                        while ((n = is.read(buf)) > 0) {
                            baos.write(buf, 0, n);
                        }
                    }
                }
                byte[] body = baos.toByteArray();
                sendSimple(out, code, msg, ctype, body, false);
            }
        } finally {
            conn.disconnect();
        }
    }

    private static void sendSimple(OutputStream out, int code, String msg, String contentType, byte[] body, boolean headOnly) throws IOException {
        String hdr = "HTTP/1.1 " + code + " " + msg + "\r\n"
                + "Content-Type: " + contentType + "\r\n"
                + "Content-Length: " + body.length + "\r\n"
                + "Connection: close\r\n\r\n";
        out.write(hdr.getBytes(StandardCharsets.ISO_8859_1));
        if (!headOnly && body.length > 0) {
            out.write(body);
        }
        out.flush();
    }

    private static String readAsciiLine(InputStream in) throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream(128);
        int b;
        while ((b = in.read()) != -1) {
            if (b == '\n') {
                break;
            }
            if (b != '\r') {
                baos.write(b);
            }
        }
        if (b == -1 && baos.size() == 0) {
            return null;
        }
        return new String(baos.toByteArray(), StandardCharsets.ISO_8859_1);
    }
}
