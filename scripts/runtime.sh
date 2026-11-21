# Sourced after .env. All callers use the same backend/model/endpoint resolution.
# python3 is already a setup requirement; no installations happen here.
RUNTIME_CONFIG="$(python3 "$REPO_ROOT/services/config.py")" || exit 1
eval "$RUNTIME_CONFIG"
unset RUNTIME_CONFIG
export OLLAMA_HOST="$OLLAMA_BASE_URL"

# Upstream versions this repo is built and verified against. They live here,
# not in .env, so a git pull brings each one with the code that depends on it;
# a line for one left in an older .env is overridden (doctor.sh warns). The
# Brave MCP server is pinned by services/brave-mcp/package-lock.json.
# Open WebUI: stack.sh and the gateway are verified against this version, and
# setup.sh rebuilds the venv when it changes (data/ is kept).
OPEN_WEBUI_VERSION=0.12.3
# acp-bridge (the Xcode, Android Studio and VS Code agents, macOS only), a
# minimal Rust ACP<->local-model adapter, used instead of larger agent CLIs
# that phone home even with telemetry disabled (see docs/privacy.md). setup.sh
# --editors builds it from this tag, refuses to build unless the tag is this
# exact commit, and applies editors/acp/acp-bridge.patch + queue.patch (needs
# Rust: https://rustup.rs).
ACP_BRIDGE_VERSION=0.9.2
ACP_BRIDGE_COMMIT=abadae136c6cab4ae085c050675b16e4599ca676

# Speech-to-text for Open WebUI's voice input: OpenAI's Whisper small (MIT) in
# SYSTRAN's CTranslate2 build, pinned to a Hugging Face commit and to each
# file's SHA-256 (approved 2026-10-24). setup.sh downloads it once; Open WebUI
# then reads it from this folder and never asks the Hub (stack.sh).
WHISPER_REPO=Systran/faster-whisper-small
WHISPER_REVISION=536b0662742c02347bc0e980a01041f333bce120
WHISPER_DIR="$REPO_ROOT/data/whisper/faster-whisper-small"
WHISPER_SHA256="b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828  config.json
3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671  model.bin
fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab  tokenizer.json
34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913  vocabulary.txt"

# True when every pinned file is in $1 (default: WHISPER_DIR) with its hash.
whisper_model_ok() {
  (cd "${1:-$WHISPER_DIR}" 2>/dev/null && shasum -a 256 -c --status <<<"$WHISPER_SHA256" 2>/dev/null)
}

# Text-to-speech for Open WebUI's spoken replies: Kyutai's Pocket TTS (MIT
# code, CC BY 4.0 weights) in the version without voice cloning, pinned to a
# Hugging Face commit and to each file's SHA-256 (approved 2026-11-21). The
# voices are the English ones whose recordings are CC0 or CC BY 4.0
# (docs/compliance.md); cosette and jean (non-commercial sources) are left
# out. setup.sh installs the package into Open WebUI's venv, which already
# has all its dependencies, and downloads the files once; services/tts.py
# then reads only this folder.
POCKET_TTS_VERSION=4.0.1
TTS_REPO=kyutai/pocket-tts-without-voice-cloning
TTS_REVISION=a7056f505a4a8ca72d8b5fb1440071d6f1a35739
TTS_DIR="$REPO_ROOT/data/tts/pocket-tts"
TTS_SHA256="4c56cbd171c63e8a26ea61f5d48b8a0cd8f3c51f4652c0ab9a19bfcced8c931d  languages/english/model.safetensors
f498428e1eafee50492f7be13dc9bfafcfc12e508cd0eb1b01c92ecd5d8c6687  languages/english/tokenizer.json
5850f417028fb2bf6de31e5e395e56ee7a21ac0e52ef31aebd4a6a2847d72e9c  languages/english/embeddings/alba.safetensors
626a19a37e3cbf5cac1e6893748c3f0dd2081b26b1ce787ae0deb42cb1ddb7f6  languages/english/embeddings/anna.safetensors
3073cbb90cd659fbfe15aa38449ddd4588c6d6c1a1de64fa36422bbb95f96b4e  languages/english/embeddings/azelma.safetensors
a4510681c5ca6ac978b9fee83fc8a0d6569f7627b380caab0c5d23c53e4c0607  languages/english/embeddings/bill_boerst.safetensors
90309a130521328aa79f33b5ccc6008ba26163f621967455c0ed5c7b9e2854fd  languages/english/embeddings/caro_davy.safetensors
007c66f069aa3a564139974e5d4e1e1902ae95d91e76963bee64f4309a75cf8f  languages/english/embeddings/charles.safetensors
ea923ff050147966af1c7ebd0978fd16f099ead813dfcd1fd2f927d709307f50  languages/english/embeddings/eponine.safetensors
4444e6c2671a068ce385bba95fa6dd079e6432e51979ad1bfccd48d618363412  languages/english/embeddings/eve.safetensors
2c3cde0d2324a9bf4d77dc28f9bfb9fe78e8e1f8c29a412f035fb4855b09fda3  languages/english/embeddings/fantine.safetensors
566330f66e20f95efd4fbea1e399e26dd84cf8e3ab1606e0114604e473dbc9fd  languages/english/embeddings/george.safetensors
f802b7b0ce91578dc5448e1cdf4827695e64a34cc6b2f95989dc335082522887  languages/english/embeddings/jane.safetensors
2bfe465c053195e9650cbdee889de3c941971ced3f2c69f71ad3e91cde202948  languages/english/embeddings/javert.safetensors
05621a1fa88bfe110063dd6fd206d0262891e374a36a04edc309317e961f14c9  languages/english/embeddings/marius.safetensors
fc75f7c7cefa8c0b1957ac564037dfaac053dd067ceeffff27982f87314b5a35  languages/english/embeddings/mary.safetensors
9f6538650ed3b664ab847d05244f51f04db22ce7ea00e2b285f51d91d6308ce0  languages/english/embeddings/michael.safetensors
940ebd4c051aec0a9f7802f5ba36f3265be68029f5ae01c4b1322d50cfb4e03d  languages/english/embeddings/paul.safetensors
f0eb3f23bb8e2ce5203a27ee4369ebeba07eda564cecebd84ccbdb4d9507cbca  languages/english/embeddings/peter_yearsley.safetensors
5f1131db588c711127179a65f9eaaeb23b1ff0f5d460352e066c447858abdeb8  languages/english/embeddings/stuart_bell.safetensors
fe136ebb9c88b65803e73ab8fc04fcc7faaa5aa790559bdab3d2382826eea44a  languages/english/embeddings/vera.safetensors"

# True when every pinned file is in $1 (default: TTS_DIR) with its hash.
tts_model_ok() {
  (cd "${1:-$TTS_DIR}" 2>/dev/null && shasum -a 256 -c --status <<<"$TTS_SHA256" 2>/dev/null)
}
