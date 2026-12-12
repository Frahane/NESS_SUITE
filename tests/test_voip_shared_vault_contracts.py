"""Static release contracts for the NESS Voice shared-vault migration."""
from pathlib import Path
import ast

ROOT = Path(__file__).resolve().parents[1]


def test_voice_loads_the_shared_ness_vault_before_deferred_voice_boot():
    html = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
    crypto_pos = html.index('/static/js/ness-crypto.js?v=3')
    runtime_pos = html.index('/static/js/ness-suite-runtime.js?v=22')
    storage_pos = html.index('/static/js/voice-identity-storage.js?v=1')
    voice_pos = html.index('/static/js/voip.js?v=72')
    assert crypto_pos < runtime_pos < storage_pos < voice_pos


def test_new_voice_identity_records_persist_only_the_shared_vault_envelope():
    js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
    create = js[js.index("async function createIdentity()"):js.index("function presentStandaloneIdentityGate()")]
    assert "keyStorageVersion: 2" in create
    assert "privateKeyEnvelope" in create
    assert "await createIdentityIfAbsent(record)" in create
    assert "privateKey: privateKey" not in create
    assert "vaultKey:" not in create
    assert "privateBlob:" not in create


def test_legacy_voice_key_reader_is_read_only_and_migrates_before_replacing_record():
    js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
    reader_start = js.index("async function decryptLocalPrivate(rec)")
    reader_end = js.index("async function validateAndImportIdentityPrivateKey", reader_start)
    reader = js[reader_start:reader_end]
    assert "rec.privateKeyEnvelope" in reader
    assert "rec.privateBlob && rec.vaultKey" in reader
    assert "One-time compatibility reader" in reader
    activation_start = js.index("async function activateStoredIdentity(saved)")
    activation_end = js.index("async function registerIdentity()", activation_start)
    activation = js[activation_start:activation_end]
    assert "await createLocalVault(privateJwk, saved.walletId)" in activation
    assert "compareAndSwapPrimary(idb, saved, migrated)" in activation
    assert 'result.status === "conflict"' in activation
    assert "privateKeyEnvelope" in activation


def test_restore_path_also_writes_only_shared_vault_envelopes():
    js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
    prepare = js[js.index("async function prepareRestorePayload(passphrase)"):js.index("async function saveRestoredState", js.index("async function prepareRestorePayload(passphrase)"))]
    commit = js[js.index("async function commitRestoredIdentity()"):js.index("async function bootstrap()", js.index("async function commitRestoredIdentity()"))]
    assert "createLocalVault(privateJwk, walletId)" in prepare
    assert "privateKeyEnvelope" in prepare
    assert "keyStorageVersion: 2" in commit
    assert "privateKeyEnvelope: restored.privateKeyEnvelope" in commit
    assert "vaultKey:" not in commit
    assert "privateBlob:" not in commit
    assert "pendingRestoreId" in commit
    assert "rollbackRestore" in commit


def test_voice_checks_vault_orphaning_and_fails_closed_without_the_shared_vault():
    js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
    vault = (ROOT / "static/js/ness-crypto.js").read_text(encoding="utf-8")
    runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
    assert "window.__NESS_SUITE_VAULT_ORPHANED" in js
    assert "await vault.ensureVault()" in js
    assert "vault.encryptJson" in js and "vault.decryptJson" in js
    assert "rawMeta !== null && !validateMeta(meta)" in vault
    assert "getExistingDeviceSecret()" in vault
    assert "Do not create a replacement" in vault
    assert "parsedVaultMeta" in runtime and "Automatic encrypted writes are paused" in runtime


def test_voice_javascript_has_no_html_string_injection_sink():
    js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
    for sink in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write(", "eval("):
        assert sink not in js
    assert 'amountNode.replaceChildren(document.createTextNode(`${exactNch(raw)} `))' in js
    assert 'amountUnit.textContent = "NCH"' in js


def test_voice_page_has_no_remote_font_or_inline_style_dependency():
    html = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
    app = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "fonts.googleapis.com" not in html
    assert "fonts.gstatic.com" not in html
    assert "style=" not in html
    voice_csp = app[app.index('if request.path == "/voip":'):app.index('else:', app.index('if request.path == "/voip":'))]
    assert "style-src 'self';" in voice_csp
    assert "font-src 'self';" in voice_csp
    assert "https://fonts.googleapis.com" not in voice_csp
    assert "https://fonts.gstatic.com" not in voice_csp


def test_voice_audio_profile_is_a_real_opus_sender_bitrate_preset_not_a_fake_slider():
    html = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
    assert 'id="audio-profile-status" role="status" aria-live="polite"' in html
    for value in ('value="economy"', 'value="balanced"', 'value="quality"'):
        assert value in html
    assert '"audio/opus"' in js
    assert 'params.encodings[0].maxBitrate = max' in js
    assert 'params.encodings[0].maxBitrate = target' in js
    assert 'setAudioProfileStatus' in js
    assert 'if (loss > 0.08) target = Math.min(target, 16000);' in js
    assert 'else if (loss > 0.03) target = Math.min(target, 24000);' in js


def test_voice_sales_release_gate_remains_hard_closed():
    source = (ROOT / "voip.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_voip_purchase_binding_ready")
    assert any(isinstance(node, ast.Return) and isinstance(node.value, ast.Constant) and node.value.value is False for node in function.body)


def test_voice_docs_match_current_push_and_crypto_architecture():
    docs = (ROOT / "docs/NESS_VOICE.md").read_text(encoding="utf-8")
    identity_doc = (ROOT / "docs/NESS_VOICE_IDENTITY_AND_PURCHASE_SAFETY.md").read_text(encoding="utf-8")
    assert "does not include a push-notification service" not in docs
    assert "background and closed-browser push delivery are not supported" not in docs
    assert "NessVault" in docs and "same-origin XSS" in docs
    assert "the current xPub keys re-pasted" not in identity_doc
    assert "full BIP32 derivation test is still a distinct acceptance item" in identity_doc
    assert "_voip_purchase_binding_ready()" in identity_doc
