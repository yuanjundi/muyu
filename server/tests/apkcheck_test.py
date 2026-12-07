#!/usr/bin/env python3
"""APK 安全检测自测（纯本地，不需要起服务）。

用法：python3 tests/apkcheck_test.py [path/to/valid.apk]
不传参数时会构造合成包测试异常场景。
"""

from __future__ import annotations

import io
import os
import sys
import warnings
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
warnings.filterwarnings("ignore")

import apkcheck  # noqa: E402

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  \033[32m✓\033[0m " + name)
    else:
        FAIL += 1
        print("  \033[31m✗\033[0m " + name + "  " + str(detail)[:160])


def main() -> int:
    valid = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "..", "dist", "电子木鱼-v1.9.0.apk")
    old = os.path.join(ROOT, "..", "dist", "电子木鱼-v1.8.1.apk")

    print("\n[1] 合法包（yuanjundi 签名）")
    if not os.path.isfile(valid):
        print("缺少合法 APK：" + valid)
        return 2
    data = open(valid, "rb").read()
    try:
        info = apkcheck.register_trusted(data, expected_cn="yuanjundi")
        check("登记信任指纹", info["cn"] == "yuanjundi" and len(info["sha256"]) == 64, info)
    except Exception as exc:
        check("登记信任指纹", False, exc)
        return 2
    trusted = set(apkcheck.TRUSTED_FINGERPRINTS)
    r = apkcheck.scan(data, expected_cn="yuanjundi", trusted=trusted, filename="v1.9.0.apk")
    check("签名核验通过", r["signature"]["ok"] and r["signature"]["cn"] == "yuanjundi", r["signature"])
    check("识别 v2/v3 签名方案", {"v2", "v3"} <= set(r["signature"]["schemes"]), r["signature"]["schemes"])
    check("未被拦截", r["verdict"] != "blocked", r["verdict"])
    check("解析出包名", r["safety"]["packageName"] == "com.muyu.woodfish", r["safety"]["packageName"])
    # 版本名从 APK 文件名里取，避免升版后测试写死
    import re as _re
    want_ver = _re.search(r"v?(\d+\.\d+\.\d+)", os.path.basename(valid))
    want_ver = want_ver.group(1) if want_ver else r["safety"]["versionName"]
    check("解析出版本", r["safety"]["versionName"] == want_ver,
          "%s (期望 %s)" % (r["safety"]["versionName"], want_ver))
    check("权限清单非空", len(r["safety"]["permissions"]) >= 3, r["safety"]["permissions"])
    check("SHA-256 正确", r["sha256"] == __import__("hashlib").sha256(data).hexdigest())

    print("\n[2] 旧签名包应被拒绝")
    if os.path.isfile(old):
        r2 = apkcheck.scan(open(old, "rb").read(), expected_cn="yuanjundi", trusted=trusted)
        check("CN 不符", not r2["signature"]["cnMatched"], r2["signature"]["cn"])
        check("指纹不在白名单", not r2["signature"]["fingerprintTrusted"])
        check("判定 blocked", r2["verdict"] == "blocked", r2["verdict"])
        check("有 SIGNER_CN 命中", any(f["code"] == "SIGNER_CN" for f in r2["findings"]))

    print("\n[3] 与上一版相似度")
    if os.path.isfile(old):
        r3 = apkcheck.scan(data, expected_cn="yuanjundi", trusted=trusted, previous=open(old, "rb").read())
        check("相似度可用", r3["similarity"]["available"], r3["similarity"])
        check("DEX 文件名重合 100%", r3["similarity"]["dexNameJaccard"] == 1.0, r3["similarity"])

    print("\n[4] 合成异常包")
    # 无签名 ZIP
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("classes.dex", b"dex\n035\x00" + b"A" * 2048)
        z.writestr("AndroidManifest.xml", b"\x03\x00")
    try:
        r4 = apkcheck.scan(buf.getvalue(), expected_cn="yuanjundi", trusted=trusted)
        check("无签名被拦", r4["verdict"] == "blocked", r4["verdict"])
        check("有 UNSIGNED 命中", any(f["code"] == "UNSIGNED" for f in r4["findings"]))
    except Exception as exc:
        check("无签名包不崩溃", False, exc)
    # 路径穿越
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as z:
        z.writestr("../../evil.apk", b"PK\x03\x04" + b"B" * 2048)
    try:
        r5 = apkcheck.scan(buf2.getvalue(), expected_cn="yuanjundi", trusted=trusted)
        check("路径穿越被标记", any(f["code"] == "ZIP_SLIP" for f in r5["findings"]))
    except Exception as exc:
        check("路径穿越包不崩溃", False, exc)

    print("\n[5] 非 ZIP 输入")
    try:
        apkcheck.scan(b"not a zip at all", trusted=trusted)
        check("非 ZIP 抛出 CheckError", False, "没有抛异常")
    except apkcheck.CheckError:
        check("非 ZIP 抛出 CheckError", True)

    print("\n结果：%d 通过 / %d 失败" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
