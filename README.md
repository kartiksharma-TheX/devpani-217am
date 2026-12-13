# 2:17 AM: Devpani — GitHub + Unity CI (run-7g source pack)

**Project:** 2:17 AM – Devpani · `com.monsoonlantern.devpani217` · Unity **6000.3.30f1** · URP **17.3.0**
**Source of truth:** the current 33-part HQ source index (907 files; 2,772,639,539 total ZIP bytes) — this repo
carries the small Part 01 bootstrap layer; CI fetches and hash-verifies every remaining part before Unity runs.

## What's in this repo

| File | Role |
|---|---|
| `Devpani_Phone_Part01.zip` | run-7g boot pack (8,080,045 B · SHA256 `f7431d21a6b37357…`) — Tools, 52 C#, Docs, UI/forms, fonts; latest PostFX final-wiring recovery |
| `Devpani_Drive_Parts_Index.json` | Updated 33-part index (13,021 B · SHA256 `734c30fa98d53780…`) — points Part01 at the latest PostFX fix; [Drive copy](https://drive.google.com/file/d/1U1BHDvFbMp7hIz8QyNUxGNSffqlUSq5M/view) |
| `.github/workflows/android-apk.yml` | Drive-bootstrap Android APK build (verbatim copy of packed `Docs/PHONE_WORKFLOW.yml`) |
| `.github/workflows/windows-x64.yml` | Drive-bootstrap Windows x64 build (handoff §4.2 spec) |
| `Devpani_ModelUpgrade/DRIVE_BACKUP_IDS*.json` | Drive mirror locks required by the CI `static_audit.py` preflight |

`Part02..33.zip`, `Library/`, `BuildOutput/`, keystores and every other secret are git-ignored on purpose.

## Secrets (Repo ▸ Settings ▸ Secrets and variables ▸ Actions)

Required: `UNITY_EMAIL`, `UNITY_PASSWORD` (email/password Unity login; no values in chat/git ever).
Optional Pro/Plus: `UNITY_SERIAL`. Optional friend signing — ALL FOUR or NONE:
`ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASS`, `ANDROID_KEYALIAS_NAME`, `ANDROID_KEYALIAS_PASS`.
None set ⇒ debug-signed APK (fresh installs work on every Android 10+ ARM64 phone).

## Run order (one Unity seat at a time; concurrency `cancel-in-progress: false`)

1. **Devpani Android APK (HQ Drive N-ZIP)** → `backend=mono` (first compile + Avatar/HLSL/Validator gate APK)
2. **Devpani Windows x64 (HQ Drive N-ZIP)** → whole-folder zip artifact
3. **Devpani Android APK** → `backend=il2cpp` (release ARM64 for friends)

Every run: Part01 bootstrap → anonymous Drive fetch (bytes+SHA256 per part) → safe unpack (per-file
SHA256/CRC + HD/model/character/foley receipts) → offline audits (`static_audit`, `audit_layout`,
VO manifest parity, `check_vo_dropins`) → GameCI `unity-builder@v6` → APK/EXE + SHA256 in the run summary
→ artifacts (7–14 day retention).

**Never** paste passwords, Unity credentials, keystores or tokens into chat, commits, issues or this YAML.
