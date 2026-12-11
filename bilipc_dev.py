import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

__version__ = "1.0.0"

EXE_NAMES = ("哔哩哔哩.exe", "bilibili.exe")
CONF_PASSWORD = hashlib.md5(b"biliPc").hexdigest().encode("ascii")
DEV_FLAG = "IS_CONFIG_DEV"
DEV_PASSWORD = "TEMP_DEV_PWD"
RUNTIME_FLAG = "enableDevMode"


def _gmul(a, b):
    r = 0
    for _ in range(8):
        if b & 1:
            r ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return r


def _build_sbox():
    inv = [0] * 256
    for i in range(1, 256):
        for j in range(1, 256):
            if _gmul(i, j) == 1:
                inv[i] = j
                break
    sbox = [0] * 256
    for i in range(256):
        x = inv[i]
        s = x
        for _ in range(4):
            x = ((x << 1) | (x >> 7)) & 0xFF
            s ^= x
        sbox[i] = s ^ 0x63
    rsbox = [0] * 256
    for i, v in enumerate(sbox):
        rsbox[v] = i
    return sbox, rsbox


SBOX, RSBOX = _build_sbox()
MUL = {n: [_gmul(i, n) for i in range(256)] for n in (2, 3, 9, 11, 13, 14)}


def _expand_key(key):
    nk = len(key) // 4
    nr = nk + 6
    words = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    rcon = 1
    for i in range(nk, 4 * (nr + 1)):
        t = list(words[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [SBOX[b] for b in t]
            t[0] ^= rcon
            rcon = _gmul(rcon, 2)
        elif nk > 6 and i % nk == 4:
            t = [SBOX[b] for b in t]
        words.append([words[i - nk][j] ^ t[j] for j in range(4)])
    return words, nr


def _add_round_key(state, words, rnd):
    for c in range(4):
        w = words[rnd * 4 + c]
        for r in range(4):
            state[c][r] ^= w[r]


def _sub_bytes(state):
    for c in range(4):
        for r in range(4):
            state[c][r] = SBOX[state[c][r]]


def _inv_sub_bytes(state):
    for c in range(4):
        for r in range(4):
            state[c][r] = RSBOX[state[c][r]]


def _shift_rows(state):
    state[:] = [[state[(c + r) % 4][r] for r in range(4)] for c in range(4)]


def _inv_shift_rows(state):
    state[:] = [[state[(c - r) % 4][r] for r in range(4)] for c in range(4)]


def _mix_columns(state):
    for c in range(4):
        a0, a1, a2, a3 = state[c]
        state[c][0] = MUL[2][a0] ^ MUL[3][a1] ^ a2 ^ a3
        state[c][1] = a0 ^ MUL[2][a1] ^ MUL[3][a2] ^ a3
        state[c][2] = a0 ^ a1 ^ MUL[2][a2] ^ MUL[3][a3]
        state[c][3] = MUL[3][a0] ^ a1 ^ a2 ^ MUL[2][a3]


def _inv_mix_columns(state):
    for c in range(4):
        a0, a1, a2, a3 = state[c]
        state[c][0] = MUL[14][a0] ^ MUL[11][a1] ^ MUL[13][a2] ^ MUL[9][a3]
        state[c][1] = MUL[9][a0] ^ MUL[14][a1] ^ MUL[11][a2] ^ MUL[13][a3]
        state[c][2] = MUL[13][a0] ^ MUL[9][a1] ^ MUL[14][a2] ^ MUL[11][a3]
        state[c][3] = MUL[11][a0] ^ MUL[13][a1] ^ MUL[9][a2] ^ MUL[14][a3]


def _encrypt_block(block, words, nr):
    s = [list(block[4 * c:4 * c + 4]) for c in range(4)]
    _add_round_key(s, words, 0)
    for rnd in range(1, nr):
        _sub_bytes(s)
        _shift_rows(s)
        _mix_columns(s)
        _add_round_key(s, words, rnd)
    _sub_bytes(s)
    _shift_rows(s)
    _add_round_key(s, words, nr)
    return bytes(b for c in range(4) for b in s[c])


def _decrypt_block(block, words, nr):
    s = [list(block[4 * c:4 * c + 4]) for c in range(4)]
    _add_round_key(s, words, nr)
    for rnd in range(nr - 1, 0, -1):
        _inv_shift_rows(s)
        _inv_sub_bytes(s)
        _add_round_key(s, words, rnd)
        _inv_mix_columns(s)
    _inv_shift_rows(s)
    _inv_sub_bytes(s)
    _add_round_key(s, words, 0)
    return bytes(b for c in range(4) for b in s[c])


def _cbc_encrypt(key, iv, data):
    words, nr = _expand_key(key)
    prev = iv
    out = bytearray()
    for i in range(0, len(data), 16):
        block = bytes(x ^ y for x, y in zip(data[i:i + 16], prev))
        prev = _encrypt_block(block, words, nr)
        out += prev
    return bytes(out)


def _cbc_decrypt(key, iv, data):
    words, nr = _expand_key(key)
    prev = iv
    out = bytearray()
    for i in range(0, len(data), 16):
        block = data[i:i + 16]
        plain = _decrypt_block(block, words, nr)
        out += bytes(x ^ y for x, y in zip(plain, prev))
        prev = block
    return bytes(out)


def _pad(data):
    n = 16 - len(data) % 16
    return data + bytes([n]) * n


def _unpad(data):
    n = data[-1] if data else 0
    if n < 1 or n > 16 or data[-n:] != bytes([n]) * n:
        raise ValueError("invalid padding")
    return data[:-n]


def _conf_key(iv):
    salt = iv.decode("utf-8", "replace").encode("utf-8")
    return hashlib.pbkdf2_hmac("sha512", CONF_PASSWORD, salt, 10000, 32)


def decrypt_conf(raw):
    if len(raw) < 17 or raw[16:17] != b":":
        raise ValueError("not a conf payload")
    iv = raw[:16]
    return _unpad(_cbc_decrypt(_conf_key(iv), iv, raw[17:])).decode("utf-8")


def encrypt_conf(text):
    iv = os.urandom(16)
    return iv + b":" + _cbc_encrypt(_conf_key(iv), iv, _pad(text.encode("utf-8")))


def read_conf(path):
    raw = Path(path).read_bytes()
    if raw.lstrip().startswith(b"{"):
        return json.loads(raw.decode("utf-8-sig")), False
    return json.loads(decrypt_conf(raw)), True


def write_conf(path, obj, encrypted):
    text = json.dumps(obj, ensure_ascii=False, indent="\t")
    data = encrypt_conf(text) if encrypted else text.encode("utf-8")
    target = Path(path)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)


def _reg_value(key, name):
    import winreg
    try:
        value, _ = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return value if isinstance(value, str) else None


def _registry_hints():
    import winreg
    roots = (
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    hints = []
    for root, sub in roots:
        try:
            base = winreg.OpenKey(root, sub)
        except OSError:
            continue
        with base:
            try:
                count = winreg.QueryInfoKey(base)[0]
            except OSError:
                continue
            for i in range(count):
                try:
                    child = winreg.OpenKey(base, winreg.EnumKey(base, i))
                except OSError:
                    continue
                with child:
                    label = _reg_value(child, "DisplayName") or ""
                    low = label.lower()
                    if "bilibili" not in low and "哔哩" not in label:
                        continue
                    for field in ("DisplayIcon", "InstallLocation"):
                        value = _reg_value(child, field)
                        if value:
                            hints.append(value)
    return hints


def _resolve_exe(hint):
    text = str(hint).strip()
    for sep in ('",', ","):
        if sep in text:
            text = text.split(sep)[0]
    text = text.strip().strip('"')
    if not text:
        return None
    path = Path(text)
    if path.suffix.lower() == ".exe":
        if path.exists() and path.name in EXE_NAMES:
            return path
        if path.exists() and "bilibili" in str(path.parent).lower():
            for name in EXE_NAMES:
                cand = path.parent / name
                if cand.exists():
                    return cand
    else:
        path = path.parent if path.suffix else path
        for _ in range(3):
            for name in EXE_NAMES:
                cand = path / name
                if cand.exists():
                    return cand
            path = path.parent
    return None


def _default_dirs():
    dirs = []
    for var in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432"):
        base = os.environ.get(var)
        if base:
            dirs.append(Path(base) / "bilibili")
            dirs.append(Path(base) / "Programs" / "bilibili")
            dirs.append(Path(base) / "Bilibili")
    for drive in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = Path(f"{drive}:\\")
        if not root.exists():
            continue
        dirs.append(root / "bilibili")
        dirs.append(root / "Bilibili")
        dirs.append(root / "Program Files" / "bilibili")
        dirs.append(root / "Program Files (x86)" / "bilibili")
        dirs.append(root / "Programs" / "bilibili")
        dirs.append(root / "Apps" / "bilibili")
    return dirs


def _search_drives():
    for drive in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = Path(f"{drive}:\\")
        if not root.exists():
            continue
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for child in children:
            try:
                if not child.is_dir():
                    continue
                found = _resolve_exe(child)
                if found:
                    yield found
                for sub in child.iterdir():
                    if sub.is_dir():
                        found = _resolve_exe(sub)
                        if found:
                            yield found
            except OSError:
                continue


def find_exe(explicit=None):
    if explicit:
        found = _resolve_exe(explicit)
        if found:
            return found
        raise SystemExit(f"指定的路径中没有找到客户端: {explicit}")
    for hint in _registry_hints():
        found = _resolve_exe(hint)
        if found:
            return found
    for folder in _default_dirs():
        found = _resolve_exe(folder)
        if found:
            return found
    for found in _search_drives():
        return found
    raise SystemExit("未找到哔哩哔哩.exe，请用 --exe 手动指定安装路径")


def user_data_dir(explicit=None):
    if explicit:
        return Path(explicit)
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise SystemExit("无法读取 APPDATA 环境变量")
    primary = Path(appdata) / "bilibili"
    if (primary / "settings.json").exists():
        return primary
    local = os.environ.get("LOCALAPPDATA")
    if local:
        fallback = Path(local) / "bilibili"
        if (fallback / "settings.json").exists():
            return fallback
    return primary


def kill_client(exe):
    result = subprocess.run(
        ["taskkill", "/F", "/T", "/IM", exe.name],
        capture_output=True,
        text=True,
        errors="ignore",
    )
    return result.returncode == 0


def _is_running(exe):
    try:
        raw = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {exe.name}", "/NH"],
            capture_output=True,
        ).stdout
    except OSError:
        return False
    for encoding in ("mbcs", "utf-8", "gbk"):
        try:
            text = raw.decode(encoding, "ignore")
            break
        except LookupError:
            continue
    else:
        text = ""
    return exe.name.lower() in text.lower()


def _wait_exit(exe, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _is_running(exe):
            return True
        time.sleep(0.5)
    return False


def launch_client(exe):
    os.startfile(str(exe))


def _wait_log_touched(log, started, timeout=30.0):
    while time.time() - started < timeout:
        try:
            if log.exists() and log.stat().st_mtime > started:
                return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


def _new_password():
    return hashlib.md5(os.urandom(16)).hexdigest()


def _load_runtime(path):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _write_runtime(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


def enable(exe, data_dir, dry=False, relaunch=True):
    settings = data_dir / "settings.json"
    runtime = data_dir / ".runtime"
    if not settings.exists():
        raise SystemExit(f"缺少配置文件: {settings}\n请先手动启动一次客户端再运行本工具")

    cfg, encrypted = read_conf(settings)
    store = cfg.get("APP_CONFIG_STORE")
    password = store.get("devPass") if isinstance(store, dict) else None
    generated = False
    if not password:
        password = _new_password()
        generated = True
    rt = _load_runtime(runtime)
    backup = settings.with_name(settings.name + ".bak")
    backup_existed = backup.exists()

    before = {
        DEV_FLAG: cfg.get(DEV_FLAG),
        DEV_PASSWORD: DEV_PASSWORD in cfg,
        RUNTIME_FLAG: rt.get(RUNTIME_FLAG),
    }

    def backup_label():
        if backup_existed:
            return f"{backup.name} 已存在，保持不变"
        return f"将创建 {backup.name}" if not backup.exists() else f"已创建 {backup.name}"

    def report():
        return [
            ("客户端", str(exe)),
            ("配置", str(settings)),
            ("加密格式", "conf v10 (AES-256-CBC)" if encrypted else "明文 JSON"),
            ("开发密码", password + ("（新生成）" if generated else "")),
            (DEV_FLAG, f"{before[DEV_FLAG]} -> True"),
            (DEV_PASSWORD, f"{before[DEV_PASSWORD]} -> True"),
            (f".runtime.{RUNTIME_FLAG}", f"{before[RUNTIME_FLAG]} -> True"),
            ("备份", backup_label()),
        ]

    def dump():
        rows = report()
        width = max(len(k) for k, _ in rows) + 2
        for key, value in rows:
            print(f"  {key:<{width}}{value}")

    if dry:
        dump()
        print("\n  dry-run 结束，未做任何修改")
        return report()

    running = kill_client(exe)
    if running:
        _wait_exit(exe)

    if not backup.exists():
        shutil.copy2(settings, backup)

    if generated and isinstance(store, dict):
        store["devPass"] = password
    cfg[DEV_FLAG] = True
    cfg[DEV_PASSWORD] = password
    write_conf(settings, cfg, encrypted)

    rt[RUNTIME_FLAG] = True
    _write_runtime(runtime, rt)

    started = time.time()
    launched = False
    if relaunch:
        launch_client(exe)
        launched = _wait_log_touched(data_dir / "logs" / "main.log", started)

    persisted = None
    if launched:
        time.sleep(6)
        try:
            after, _ = read_conf(settings)
            persisted = bool(after.get(DEV_FLAG)) and bool(after.get(DEV_PASSWORD))
        except (OSError, ValueError):
            persisted = False

    dump()
    print()
    print("  开发者模式: 已开启")
    if not relaunch:
        print("  客户端: 未启动（--no-launch）")
    else:
        state = "已重启" if running else "已启动"
        print(f"  客户端: {state}" + ("" if launched else "（未确认到启动，请手动打开客户端）"))
    if persisted is True:
        print("  持久化: 通过（客户端重启后配置仍然保留）")
    elif persisted is False:
        print("  持久化: 未通过（客户端重写配置后字段丢失，请提交 issue）")
    return report()


def restore(exe, data_dir, relaunch=True):
    settings = data_dir / "settings.json"
    backup = settings.with_name(settings.name + ".bak")
    runtime = data_dir / ".runtime"
    if not backup.exists():
        raise SystemExit(f"没有可用的备份: {backup}")
    kill_client(exe)
    _wait_exit(exe)
    shutil.copy2(backup, settings)
    rt = _load_runtime(runtime)
    rt.pop(RUNTIME_FLAG, None)
    _write_runtime(runtime, rt)
    print(f"  已从 {backup.name} 还原配置")
    print("  开发者模式: 已关闭")
    if relaunch:
        launch_client(exe)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="bilipc-dev",
        description="为哔哩哔哩 PC 客户端一键开启开发者模式（Windows）",
    )
    parser.add_argument("--exe", help="手动指定客户端可执行文件或安装目录")
    parser.add_argument("--user-data", help="手动指定客户端数据目录（默认 %%APPDATA%%\\bilibili）")
    parser.add_argument("--dry-run", action="store_true", help="只校验不修改")
    parser.add_argument("--restore", action="store_true", help="还原备份并关闭开发者模式")
    parser.add_argument("--no-launch", action="store_true", help="修改后不启动客户端")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    exe = find_exe(args.exe)
    data_dir = user_data_dir(args.user_data)
    if args.restore:
        restore(exe, data_dir, relaunch=not args.no_launch)
        return 0
    enable(exe, data_dir, dry=args.dry_run, relaunch=not args.no_launch)
    return 0


if __name__ == "__main__":
    sys.exit(main())
