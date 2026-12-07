# ============================================================
# updater.py  —  Bot ka self-updater
#
# Bot startup par UPDATE_URL (license_common.py mein set) se
# manifest.json fetch karta hai. Naya version mile to sirf woh
# files download karta hai jo badli hain, replace karta hai, aur
# bot khud ko restart kar leta hai.
#
# Manifest RSA-signed hota hai (license private key se) — bot use
# embedded public key se verify karta hai, warna update reject.
#
# Sirf CODE files touch hoti hain — pw_profile / license.key /
# bot_settings.json / usage / gemini_keys.txt / fb_cookies*.json /
# transfer_*.fbjkey ko kabhi haath nahi lagta.
#
# Koi external library nahi.
# ============================================================

import hashlib
import json
import os
import time
import urllib.request

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")

# Updater in files ko hi replace kar sakta hai (data/creds kabhi nahi)
UPDATABLE = {
    "fb_joiner.py", "license_common.py", "activity.py", "updater.py",
    "areas.py", "areas_cache.json", "areas_cache_duct.json", "areas_cache_garage.json",
    "duct_test_areas.json", "logout_account.py",
    "block_keywords.txt", "keywords.txt", "EMPLOYEE_SETUP.txt", "READ_ME_FIRST.txt",
    "README.txt", "START.bat", "fb_joiner_ui.py", "ui_page.html",
    "fix.py", "FIX.bat",
} | {f"START_{n}.bat" for n in range(2, 101)}   # 100 profiles ki capacity


def _sha(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except Exception:
        return ""


def _get(url: str, timeout: int = 20) -> bytes:
    # Cache-bust: GitHub raw CDN ~5 min cache karta hai, is liye har fetch par
    # unique ?t=<time> lagao — warna owner ka push (stop/keys/update) bots tak
    # der se pohanchta tha. Unique query se CDN fresh copy deta hai.
    sep = "&" if "?" in url else "?"
    url = f"{url}{sep}t={int(time.time())}"
    req = urllib.request.Request(
        url, headers={"User-Agent": _UA, "Cache-Control": "no-cache",
                      "Pragma": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ── Owner ka remote ON/OFF switch ────────────────────────────
# Owner  service_control.py  se ek signed  service.json  banata hai aur GitHub
# (UPDATE_URL) par upload kar deta hai. Har bot START par + har 2 min chalte
# hue ise check karta hai. Owner jab chahe sab (ya kuch chunide) employees ke
# bot rok/chalu kar sakta hai — unke PC chhue bina.
def check_service(update_url: str) -> dict:
    """
    service.json fetch + RSA-verify. Return:
      {"enabled": bool, "message": str, "off": [employee names lowercased]}
    Fetch fail / file na ho / signature galat -> {"enabled": True, ...}
    (FAIL-OPEN — GitHub down ho ya owner ne setup na kiya ho to bot na ruke.)
    """
    off_none = {"enabled": True, "message": "", "off": []}
    update_url = (update_url or "").strip().rstrip("/")
    if not update_url:
        return off_none
    try:
        data = json.loads(_get(update_url + "/service.json", timeout=10).decode("utf-8"))
    except Exception:
        return off_none
    sig = data.pop("sig", "")
    try:
        import license_common as lic
        body = json.dumps(data, separators=(",", ":"), sort_keys=True)
        if not lic._verify(lic._b64u(body.encode()), sig,
                           lic.LICENSE_PUBKEY_N, lic.LICENSE_PUBKEY_E):
            return off_none
    except Exception:
        return off_none
    return {
        "enabled": bool(data.get("enabled", True)),
        "message": str(data.get("message", "")),
        "off": [str(x).strip().lower() for x in data.get("off", []) if str(x).strip()],
    }


def fetch_license_key(update_url: str, employee: str) -> str:
    """Admin ki publish ki hui keys.json se IS employee ki nayi key lo.

    Owner  renew_keys.py  chala kar signed keys.json upload karta hai.
    Bot use khud utha kar apni key laga leta hai - admin ko .fbjkey
    bhejne ki zaroorat nahi rehti.

    Signature galat / file na ho / net na ho -> "" (kuch nahi badalta)."""
    update_url = (update_url or "").strip().rstrip("/")
    if not update_url or not (employee or "").strip():
        return ""
    try:
        data = json.loads(_get(update_url + "/keys.json", timeout=12).decode("utf-8"))
    except Exception:
        return ""
    sig = data.pop("sig", "")
    try:
        import license_common as lic
        body = json.dumps(data, separators=(",", ":"), sort_keys=True)
        if not lic._verify(lic._b64u(body.encode()), sig,
                           lic.LICENSE_PUBKEY_N, lic.LICENSE_PUBKEY_E):
            return ""
    except Exception:
        return ""
    keys = data.get("keys") or {}
    if not isinstance(keys, dict):
        return ""
    return str(keys.get(employee.strip().lower(), "") or "")


def service_allows(update_url: str, employee: str):
    """Is employee ka bot chal sakta hai? -> (bool, message)."""
    s = check_service(update_url)
    if not s["enabled"]:
        return False, (s["message"] or "Bot is paused by the administrator.")
    if (employee or "").strip().lower() in s["off"]:
        return False, (s["message"] or "Your bot is paused by the administrator.")
    return True, ""


def check_and_apply(update_url: str, base_dir: str, log=print, alert=None) -> bool:
    """
    Return True agar files update hui / heal hui (caller ko chahiye ke bot
    restart kare). Net na ho / URL galat ho / manifest signature fail ->
    chup-chaap False.

    alert: optional callable(text) — agar SAME (ya purane) version par bhi
    kisi protected file ka hash manifest se match nahi karta, matlab koi
    update nahi hua tha lekin file phir bhi badli hui hai -> file MANUALLY
    EDIT/TAMPER hui hai. Aisa case original se heal kiya jata hai aur
    `alert()` ko turant call kiya jata hai (Discord alert ke liye).
    """
    update_url = (update_url or "").strip().rstrip("/")
    if not update_url:
        return False

    try:
        man = json.loads(_get(update_url + "/manifest.json", timeout=12).decode("utf-8"))
    except Exception:
        return False   # no net / no manifest — normal chalo

    files = man.get("files", {})   # {name: sha256}

    # signature verify — files-map ko canonical JSON bana ke check
    try:
        import license_common as lic
        body = json.dumps(files, separators=(",", ":"), sort_keys=True)
        ok = lic._verify(lic._b64u(body.encode()), man.get("sig", ""),
                         lic.LICENSE_PUBKEY_N, lic.LICENSE_PUBKEY_E)
        if not ok:
            log("   [update] manifest signature invalid - ignoring")
            return False
    except Exception:
        return False

    ver = str(man.get("version", ""))
    verfile = os.path.join(base_dir, ".update_ver")
    try:
        local_ver = open(verfile, encoding="utf-8").read().strip()
    except Exception:
        local_ver = ""
    # GitHub ka version LOCAL se bara hai to normal update hai (download honi
    # chahiye). Warna (same/purana version) hash-mismatch sirf tamper ho
    # sakta hai — dono cases mein neeche hash-diff nikaalte hain, farak sirf
    # itna hai ke tamper-case mein alert bhi bhejna hai.
    is_newer = False
    try:
        is_newer = int(ver) > int(local_ver or 0)
    except Exception:
        is_newer = bool(ver) and ver != local_ver

    # NEVER DOWNGRADE. Agar GitHub ka version local se bara nahi hai, kuch
    # mat karo — local same/aage hai. (Tamper-check alag se check_integrity_only
    # karta hai, aur woh sirf tab jab version bilkul match kare.)
    if not is_newer:
        if not local_ver and ver:
            try:
                open(verfile, "w", encoding="utf-8").write(ver)
            except Exception:
                pass
        return False

    to_get = [(n, s) for n, s in files.items()
              if n in UPDATABLE and _sha(os.path.join(base_dir, n)) != s]

    if not to_get:
        try:
            open(verfile, "w", encoding="utf-8").write(ver)   # loop se bacho
        except Exception:
            pass
        return False

    log(f"   [update] v{ver}: downloading {len(to_get)} file(s)...")
    staged = []
    try:
        for name, want in to_get:
            data = _get(update_url + "/" + name, timeout=40)
            if hashlib.sha256(data).hexdigest() != want:
                raise ValueError(f"{name} hash mismatch")
            tmp = os.path.join(base_dir, name + ".new")
            with open(tmp, "wb") as f:
                f.write(data)
            staged.append((tmp, os.path.join(base_dir, name)))
    except Exception as e:
        for tmp, _ in staged:
            try:
                os.remove(tmp)
            except OSError:
                pass
        log(f"   [update] failed ({str(e)[:60]}) - keeping current version")
        return False

    for tmp, dst in staged:
        try:
            os.replace(tmp, dst)
        except Exception:
            pass
    try:
        open(verfile, "w", encoding="utf-8").write(ver)
    except Exception:
        pass
    log(f"   [update] applied {len(staged)} file(s) -> v{ver}. Restarting...")
    return True


def local_version(base_dir: str) -> int:
    """Is PC par abhi installed code ka version (.update_ver ka integer).
    File na ho / khaali ho -> 0."""
    try:
        return int(open(os.path.join(base_dir, ".update_ver"),
                        encoding="utf-8").read().strip() or 0)
    except Exception:
        return 0


def remote_version(update_url: str):
    """GitHub manifest ka version (signature-verified) — kuch download NAHI.
    Net na ho / manifest na ho / signature galat -> None."""
    update_url = (update_url or "").strip().rstrip("/")
    if not update_url:
        return None
    try:
        man = json.loads(_get(update_url + "/manifest.json", timeout=12).decode("utf-8"))
    except Exception:
        return None
    files = man.get("files", {})
    try:
        import license_common as lic
        body = json.dumps(files, separators=(",", ":"), sort_keys=True)
        if not lic._verify(lic._b64u(body.encode()), man.get("sig", ""),
                           lic.LICENSE_PUBKEY_N, lic.LICENSE_PUBKEY_E):
            return None
    except Exception:
        return None
    try:
        return int(str(man.get("version", "")))
    except Exception:
        return None


def update_available(update_url: str, base_dir: str) -> dict:
    """Chalte hue bot ke liye HALKA check: naya version aaya hai ya nahi?

    Kuch apply/download NAHI karta — sirf remote manifest version vs local
    .update_ver compare karta hai. UI is se 'restart for new update' banner
    dikhata hai. Actual update sirf agle RESTART par _self_update() lagata
    hai — is se chalti hui joining kabhi beech-session mein nahi rukti.

    Return: {"available": bool, "latest": int|None, "current": int}.
    Net/manifest na mile -> {"available": False, "latest": None, "current": <local>}.
    """
    cur = local_version(base_dir)
    latest = remote_version(update_url)
    avail = bool(latest is not None and latest > cur)
    return {"available": avail, "latest": latest, "current": cur}


def check_integrity_only(update_url: str, base_dir: str, log=print, alert=None,
                         heal: bool = True) -> list:
    """
    SIRF file-tamper check — koi version update NAHI.

    Chalta hai tabhi jab GitHub manifest ka version EXACTLY local
    .update_ver jaisa ho (matlab hum jaante hain ke is version par har
    file ka sahi hash kya hona chahiye). Us surat mein agar kisi protected
    file ka hash farak hai -> file manually edit/tamper hui hai:
      - alert(text) call hota hai (Discord)
      - heal=True ho to sirf woh file(s) original se restore ho jaati hain
      - tampered filenames ki list return hoti hai

    Version match na kare (GitHub naya ya purana) -> [] (khaali). Ye
    "naya version aa gaya" wala case yahan bilkul handle nahi hota — woh
    sirf startup par _self_update() dekhta hai, taake chal rahi joining
    beech-session update ki wajah se kabhi silently na ruke.
    """
    update_url = (update_url or "").strip().rstrip("/")
    if not update_url:
        return []
    try:
        man = json.loads(_get(update_url + "/manifest.json", timeout=12).decode("utf-8"))
    except Exception:
        return []

    files = man.get("files", {})
    try:
        import license_common as lic
        body = json.dumps(files, separators=(",", ":"), sort_keys=True)
        if not lic._verify(lic._b64u(body.encode()), man.get("sig", ""),
                           lic.LICENSE_PUBKEY_N, lic.LICENSE_PUBKEY_E):
            return []
    except Exception:
        return []

    ver = str(man.get("version", ""))
    verfile = os.path.join(base_dir, ".update_ver")
    try:
        local_ver = open(verfile, encoding="utf-8").read().strip()
    except Exception:
        local_ver = ""
    if not ver or ver != local_ver:
        return []   # version match nahi -> tamper-check ka scope nahi

    bad = [(n, s) for n, s in files.items()
           if n in UPDATABLE
           and os.path.exists(os.path.join(base_dir, n))
           and _sha(os.path.join(base_dir, n)) != s]
    if not bad:
        return []

    names = ", ".join(n for n, _ in bad)
    msg = (f"FILE TAMPERING DETECTED on this PC: {names} "
           f"was/were modified outside the update system.")
    log(f"   [SECURITY] {msg}")
    if alert:
        try:
            alert(msg)
        except Exception:
            pass

    if heal:
        for name, want in bad:
            try:
                data = _get(update_url + "/" + name, timeout=40)
                if hashlib.sha256(data).hexdigest() == want:
                    tmp = os.path.join(base_dir, name + ".new")
                    with open(tmp, "wb") as f:
                        f.write(data)
                    os.replace(tmp, os.path.join(base_dir, name))
            except Exception:
                pass

    return [n for n, _ in bad]
