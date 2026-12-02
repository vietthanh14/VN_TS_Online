import glob
import os
import shutil
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JAVA_DIR = os.path.join(ROOT, "java")
BUILD_DIR = os.path.join(ROOT, "build")
OUT_CLASSES = os.path.join(BUILD_DIR, "classes")
OUT_DEX_DIR = os.path.join(BUILD_DIR, "dex")
OUT_DEX = os.path.join(BUILD_DIR, "classes_vn.dex")

SDK_ROOT = os.path.join(os.environ["LOCALAPPDATA"], "Android", "Sdk")
ANDROID_JAR = os.path.join(SDK_ROOT, "platforms", "android-36", "android.jar")
BUILD_TOOLS = os.path.join(SDK_ROOT, "build-tools", "36.0.0")
D8 = os.path.join(BUILD_TOOLS, "d8.bat")
DEXDUMP = os.path.join(BUILD_TOOLS, "dexdump.exe")


def compile_dex() -> str:
    assert os.path.exists(ANDROID_JAR), f"Missing {ANDROID_JAR}"
    assert os.path.exists(D8), f"Missing {D8}"

    for d in (OUT_CLASSES, OUT_DEX_DIR):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)

    java_files = sorted(glob.glob(os.path.join(JAVA_DIR, "**", "*.java"), recursive=True))
    assert java_files, "No .java files found"

    subprocess.run(
        ["javac", "--release", "8", "-cp", ANDROID_JAR, "-d", OUT_CLASSES, *java_files],
        check=True,
    )

    vn_classes = sorted(glob.glob(os.path.join(OUT_CLASSES, "vn", "ts", "*.class")))
    assert vn_classes, "No compiled classes in vn/ts/"

    subprocess.run([D8, "--min-api", "26", "--output", OUT_DEX_DIR, *vn_classes], check=True)
    dex_src = os.path.join(OUT_DEX_DIR, "classes.dex")
    assert os.path.exists(dex_src), "d8 did not produce classes.dex"
    shutil.copy2(dex_src, OUT_DEX)

    dump = subprocess.check_output([DEXDUMP, OUT_DEX], text=True, errors="replace")
    descs = [l.strip() for l in dump.splitlines() if "Class descriptor" in l or "Superclass" in l]
    assert any("Lvn/ts/VnApplication;" in l for l in descs), "Missing VnApplication in DEX"
    assert any("Lvn/ts/VnCdnProxy;" in l for l in descs), "Missing VnCdnProxy in DEX"
    assert not any("PSDKApplication;" in l and "Class descriptor" in l for l in descs), "Stub PSDKApplication leaked into DEX!"

    print(f"[OK] Compiled {OUT_DEX} ({os.path.getsize(OUT_DEX):,} bytes)")
    for l in descs:
        print(" ", l)
    return OUT_DEX


if __name__ == "__main__":
    compile_dex()
