import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
const base = path.resolve(import.meta.dirname, '../android/app/src/main/java/network/privateness/nesssuite');
const contract = fs.readFileSync(path.join(base, 'SuiteNotificationContract.java'), 'utf8');
const service = fs.readFileSync(path.join(base, 'IncomingCallMessagingService.java'), 'utf8');
const presenter = fs.readFileSync(path.join(base, 'SuiteNotificationPresenter.java'), 'utf8');
const main = fs.readFileSync(path.join(base, 'MainActivity.java'), 'utf8');

test('native suite notification contract only allowlists known service/event pairs', () => {
  for (const pair of ['tempmail:new_message','burn:drop_accessed','pay:payment_received','ssh:key_activated','ssh:license_activated','storage:object_created','wormhole:license_activated']) assert.ok(contract.includes(pair));
  assert.ok(contract.includes('Collections.unmodifiableMap'));
  assert.ok(!contract.includes('Map<String, Entry> EVENTS = new HashMap<>()'));
});
test('FCM dispatch separates suite service alerts from Voice call messages', () => {
  assert.ok(service.includes('SuiteNotificationContract.TYPE.equals(data.get("type"))'));
  assert.ok(service.includes('handleSuiteServiceNotification(data);'));
  assert.ok(service.includes('if (!"incoming_call".equals(type)) return;'));
});

test('Firebase token rotation refreshes both independent server registrations', () => {
  const refresh = service.match(/@Override\s+public void onNewToken\(String token\)\s*\{([\s\S]*?)\n    \}/);
  assert.ok(refresh, 'FCM token refresh callback must remain present');
  assert.ok(refresh[1].includes('NativePushRegistrar.schedule(getApplicationContext())'),
    'NESS Voice FCM registration must refresh');
  assert.ok(refresh[1].includes('NativeSuiteNotificationRegistrar.schedule(getApplicationContext())'),
    'ordinary Native Suite FCM registration must refresh after token rotation');
  const suiteRegistrar = fs.readFileSync(path.join(base, 'NativeSuiteNotificationRegistrar.java'), 'utf8');
  assert.ok(suiteRegistrar.includes('if (!prefs.getBoolean("consented", false)) return;'),
    'Suite token refresh must remain opt-in and must not enroll users automatically');
});
test('native alert content is authored locally, payload cannot override text', () => {
  assert.ok(presenter.includes('.setContentTitle(entry.title).setContentText(entry.body)'));
  assert.ok(!presenter.includes('data.get("title")'));
  assert.ok(!presenter.includes('data.get("body")'));
});
test('notification tap only accepts exact route allowlist', () => {
  assert.ok(main.includes('Arrays.asList("/", "/burn", "/invoice", "/ssh-access", "/storage", "/wormhole").contains(suiteRoute)'));
  assert.ok(!main.includes('loadUrl(suiteRoute)'));
});

test('native registration uses a separate paired-device proof and explicit product consent', () => {
  const registrar = fs.readFileSync(path.join(base, 'NativeSuiteNotificationRegistrar.java'), 'utf8');
  const identity = fs.readFileSync(path.join(base, 'NativeDeviceIdentity.java'), 'utf8');
  assert.ok(registrar.includes('ness_suite_native_alerts_v1'));
  assert.ok(registrar.includes('setMultiChoiceItems(LABELS, checked'));
  assert.ok(registrar.includes('boolean[] checked = new boolean[SERVICES.length]'));
  assert.ok(registrar.includes('/api/notifications/native/challenge'));
  assert.ok(registrar.includes('/api/notifications/native/register'));
  assert.ok(identity.includes('NESS-SUITE-NATIVE-PUSH-CHALLENGE-v1'));
  assert.ok(identity.includes('NESS-SUITE-NATIVE-PUSH-REGISTER-v1'));
  assert.ok(!registrar.includes('wallet_id') || registrar.includes('walletId'));
});

test('server has isolated encrypted native token registration, revocation and outbox', () => {
  const root = path.resolve(import.meta.dirname, '../..');
  const server = fs.readFileSync(path.join(root, 'notifications.py'), 'utf8');
  const transport = fs.readFileSync(path.join(root, 'native_suite_push_delivery.py'), 'utf8');
  assert.ok(server.includes('ness_native_suite_push_registrations'));
  assert.ok(server.includes('ness_native_suite_push_challenges'));
  assert.ok(server.includes('ness_native_suite_notification_outbox'));
  assert.ok(server.includes('NESS_NATIVE_SUITE_PUSH_STORAGE_KEY'));
  assert.ok(server.includes('NESS-SUITE-NATIVE-PUSH-REVOKE-v1'));
  assert.ok(server.includes("state='provider_accepted'")); // explicit: provider accepted, not device delivered
  assert.ok(transport.includes('apns-push-type'));
  assert.ok(transport.includes('"type": "ness_suite_notification"') === false); // payload is assembled by outbox dispatcher
  assert.ok(!transport.includes('apns-push-type\":\"voip'));
});

test('native Android service notifications remain separate from incoming-call push handling', () => {
  const receiver = fs.readFileSync(path.join(base, 'IncomingCallMessagingService.java'), 'utf8');
  const presenterNow = fs.readFileSync(path.join(base, 'SuiteNotificationPresenter.java'), 'utf8');
  assert.ok(receiver.includes('ness_suite_native_alert_dedupe_v2'));
  assert.ok(receiver.includes('if (SuiteNotificationContract.TYPE.equals(data.get("type")))'));
  assert.ok(contract.includes('ness_suite_tempmail_v1'));
  assert.ok(presenterNow.includes('entry.channelId')); 
  assert.ok(presenterNow.includes('nesssuite://service-alert/'));
});

test('Android Suite consent is preflighted against the server and creates selected OS channels before enrolment', () => {
  const registrar = fs.readFileSync(path.join(base, 'NativeSuiteNotificationRegistrar.java'), 'utf8');
  const contractFile = fs.readFileSync(path.join(base, 'SuiteNotificationContract.java'), 'utf8');
  assert.ok(registrar.includes('/api/notifications/config'));
  assert.ok(registrar.includes('native_android_service_notifications'));
  assert.ok(registrar.includes('setInstanceFollowRedirects(false)'));
  assert.ok(registrar.includes('prompt_snoozed_until'));
  assert.ok(registrar.includes('SuiteNotificationContract.serviceEntry(service)'));
  assert.ok(contractFile.includes('ness_suite_tempmail_v1'));
  assert.ok(contractFile.includes('ness_suite_burn_v1'));
  assert.ok(contractFile.includes('ness_suite_pay_v1'));
  assert.ok(contractFile.includes('ness_suite_ssh_v1'));
  assert.ok(contractFile.includes('ness_suite_storage_v1'));
  assert.ok(contractFile.includes('ness_suite_wormhole_v1'));
  assert.ok(registrar.includes('REQUEST_POST_NOTIFICATIONS'));
  assert.ok(main.includes('NativeSuiteNotificationRegistrar.REQUEST_POST_NOTIFICATIONS'));
});

test('shared Device settings bridge is available on first-party product pages without widening Voice authority', () => {
  const registrar = fs.readFileSync(path.join(base, 'NativeSuiteNotificationRegistrar.java'), 'utf8');
  assert.ok(main.includes('isTrustedNativeBridgePage(view.getUrl())'));
  assert.ok(main.includes('dispatchNativeRequest(raw, view.getUrl())'));
  assert.ok(main.includes('boolean suiteNotificationMethod'));
  assert.ok(main.includes('suiteNotificationMethod ? !isTrustedSuiteProductPage(pageUrl) : !isTrustedVoicePage(pageUrl)'));
  assert.ok(main.includes('case "getNativeSuiteNotificationPreferences"'));
  assert.ok(main.includes('case "setNativeSuiteNotificationPreferences"'));
  assert.ok(main.includes('^/burn/d/[A-Za-z0-9_-]{12,256}$'));
  assert.ok(main.includes('^/invoice/i/[A-Za-z0-9_-]{12,256}$'));
  assert.ok(main.includes('^/storage/o/[A-Za-z0-9_-]{12,256}$'));
  assert.ok(registrar.includes('static JSONObject preferenceStatus(Context context)'));
  assert.ok(registrar.includes('static JSONObject savePreferences(Activity activity, JSONArray requested)'));
  assert.ok(registrar.includes('suiteNotificationsEnabled(activity)'));
  assert.ok(registrar.includes('manager.areNotificationsEnabled()'));
  assert.ok(!registrar.includes('NativeCallAlertService.notificationsEnabled()'));
});

test('Suite preference changes revoke old grants before replacement and survive local unpairing', () => {
  const registrar = fs.readFileSync(path.join(base, 'NativeSuiteNotificationRegistrar.java'), 'utf8');
  const job = fs.readFileSync(path.join(base, 'NativePushRegistrationJob.java'), 'utf8');
  assert.ok(registrar.includes('if (needsRevoke) schedule(activity)'));
  assert.ok(registrar.includes('if (prefs.getBoolean("revocation_pending", false))'));
  assert.ok(registrar.includes('if (!revoke(context))'));
  assert.ok(registrar.includes('putBoolean("revocation_pending", false)'));
  assert.ok(registrar.includes('static boolean prepareRevocation(Context context)'));
  assert.ok(registrar.includes('prefs.getBoolean("consented", false)') && registrar.includes('storedServices(prefs).length() > 0'),
    'unpair must revoke even if registration is pending or provider acknowledgement was lost');
  assert.ok(main.includes('NativeSuiteNotificationRegistrar.prepareRevocation(this)'));
  assert.ok(main.includes('if (suiteRevocationPending) NativePushRegistrationJob.schedule(this)'));
  assert.ok(!main.includes('getSharedPreferences("ness_suite_native_alerts_v1", MODE_PRIVATE).edit().clear()'));
  assert.ok(job.includes('NativeSuiteNotificationRegistrar.fetchAndRegister(getApplicationContext())'));
});


test('iOS ordinary APNs registration is isolated from PushKit and uses dedicated Keychain storage', () => {
  const ios = path.resolve(import.meta.dirname, '../ios/NESS_SUITE');
  const registrar = fs.readFileSync(path.join(ios, 'NativeSuiteNotificationRegistrar.swift'), 'utf8');
  const identity = fs.readFileSync(path.join(ios, 'NativeDeviceIdentity.swift'), 'utf8');
  const voiceRegistrar = fs.readFileSync(path.join(ios, 'NativePushRegistrar.swift'), 'utf8');
  assert.ok(registrar.includes('private static let provider = "apns"'));
  assert.ok(registrar.includes('apns-suite-token-v1'));
  assert.ok(registrar.includes('.native-suite-push'));
  assert.ok(registrar.includes('kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly'));
  assert.ok(registrar.includes('/api/notifications/native/challenge'));
  assert.ok(registrar.includes('/api/notifications/native/register'));
  assert.ok(registrar.includes('/api/notifications/native/revoke'));
  assert.ok(identity.includes('NESS-SUITE-NATIVE-PUSH-CHALLENGE-v1'));
  assert.ok(identity.includes('NESS-SUITE-NATIVE-PUSH-REGISTER-v1'));
  assert.ok(identity.includes('NESS-SUITE-NATIVE-PUSH-REVOKE-v1'));
  assert.ok(voiceRegistrar.includes('apns_voip'));
  assert.ok(!registrar.includes('PKPushRegistry'));
  assert.ok(!registrar.includes('apns_voip'));
});

test('iOS APNs receiver validates a fixed routing contract and never navigates to payload URLs', () => {
  const ios = path.resolve(import.meta.dirname, '../ios/NESS_SUITE');
  const contractIOS = fs.readFileSync(path.join(ios, 'NativeSuiteNotificationContract.swift'), 'utf8');
  const appDelegate = fs.readFileSync(path.join(ios, 'AppDelegate.swift'), 'utf8');
  const mainController = fs.readFileSync(path.join(ios, 'NESSMainViewController.swift'), 'utf8');
  for (const pair of ['tempmail:new_message','burn:drop_accessed','pay:payment_received','ssh:key_activated','ssh:license_activated','storage:object_created','wormhole:license_activated']) {
    assert.ok(contractIOS.includes(pair));
  }
  assert.ok(appDelegate.includes('UNUserNotificationCenterDelegate'));
  assert.ok(appDelegate.includes('completionHandler([.banner, .list, .sound])'));
  assert.ok(appDelegate.includes('NativeSuiteNotificationContract.route'));
  assert.ok(!appDelegate.includes('PKPushRegistry'));
  assert.ok(mainController.includes('isTrustedNativeBridgeURL(message.frameInfo.request.url)'));
  assert.ok(mainController.includes('suitePreferenceMethod ? isTrustedSuiteProductURL(pageURL) : isTrustedVoiceURL(pageURL)'));
  assert.ok(mainController.includes('NativeSuiteNotificationRegistrar.prepareRevocation()'));
  assert.ok(mainController.includes('openNativeServiceNotification(route:'));
  assert.ok(!mainController.includes('URL(string: route)'));
});

test('iOS project includes the new registrar and routing contract in the compiled target', () => {
  const project = fs.readFileSync(path.resolve(import.meta.dirname, '../ios/NESS_SUITE.xcodeproj/project.pbxproj'), 'utf8');
  for (const file of ['NativeSuiteNotificationRegistrar.swift', 'NativeSuiteNotificationContract.swift']) {
    assert.ok(project.includes(file));
  }
  assert.equal((project.match(/NativeSuiteNotificationRegistrar\.swift in Sources/g) || []).length, 2);
  assert.equal((project.match(/NativeSuiteNotificationContract\.swift in Sources/g) || []).length, 2);
});

test('server enables iOS Suite alerts only with an actual APNs P-256 and HTTP/2 runtime', () => {
  const root = path.resolve(import.meta.dirname, '../..');
  const server = fs.readFileSync(path.join(root, 'notifications.py'), 'utf8');
  const transport = fs.readFileSync(path.join(root, 'native_suite_push_delivery.py'), 'utf8');
  assert.ok(server.includes('serialization.load_pem_private_key(key_bytes, password=None)'));
  assert.ok(server.includes('isinstance(key.curve, ec.SECP256R1)'));
  assert.ok(server.includes('with httpx.Client(http2=True, timeout=1.0)'));
  assert.ok(server.includes('"native_ios_service_notifications": _native_suite_transport_configured("apns")'));
  assert.ok(server.includes('provider == expected_provider'));
  assert.ok(transport.includes('"apns-push-type": "alert"'));
  assert.ok(!transport.includes('"apns-push-type": "voip"'));
});


test('iOS locally enforces service consent before presentation and clears revoked alerts', () => {
  const ios = path.resolve(import.meta.dirname, '../ios/NESS_SUITE');
  const registrar = fs.readFileSync(path.join(ios, 'NativeSuiteNotificationRegistrar.swift'), 'utf8');
  const contractIOS = fs.readFileSync(path.join(ios, 'NativeSuiteNotificationContract.swift'), 'utf8');
  const appDelegate = fs.readFileSync(path.join(ios, 'AppDelegate.swift'), 'utf8');
  assert.ok(registrar.includes('static func allowsNotification(_ userInfo: [AnyHashable: Any]) -> Bool'));
  assert.ok(registrar.includes('prefs.bool(forKey: "ness_suite_native_alerts_consented")'));
  assert.ok(registrar.includes('storedServices().contains(service)'));
  assert.ok(registrar.includes('removeDeliveredNotifications(for: removedServices)'));
  assert.ok(registrar.includes('allowExpired: true'));
  assert.ok(contractIOS.includes('allowExpired: Bool = false'));
  assert.ok(appDelegate.includes('NativeSuiteNotificationRegistrar.allowsNotification'));
});

test('iOS ordinary APNs requests use stable collapse identifiers and safe transient topic handling', () => {
  const root = path.resolve(import.meta.dirname, '../..');
  const transport = fs.readFileSync(path.join(root, 'native_suite_push_delivery.py'), 'utf8');
  const server = fs.readFileSync(path.join(root, 'notifications.py'), 'utf8');
  assert.ok(transport.includes('"apns-collapse-id": event_id'));
  assert.ok(server.includes('elif not _native_suite_topic_matches(provider, str(live["app_id"] or ""))'));
  assert.ok(server.includes('outcome = "retry"'));
});

test('native Suite receipts are signed, bounded and explicitly distinguish app receipt from opening', () => {
  const root = path.resolve(import.meta.dirname, '../..');
  const server = fs.readFileSync(path.join(root, 'notifications.py'), 'utf8');
  const androidRegistrar = fs.readFileSync(path.join(base, 'NativeSuiteNotificationRegistrar.java'), 'utf8');
  const androidIdentity = fs.readFileSync(path.join(base, 'NativeDeviceIdentity.java'), 'utf8');
  const androidService = fs.readFileSync(path.join(base, 'IncomingCallMessagingService.java'), 'utf8');
  const androidPresenter = fs.readFileSync(path.join(base, 'SuiteNotificationPresenter.java'), 'utf8');
  const androidMain = fs.readFileSync(path.join(base, 'MainActivity.java'), 'utf8');
  const ios = path.resolve(import.meta.dirname, '../ios/NESS_SUITE');
  const iosRegistrar = fs.readFileSync(path.join(ios, 'NativeSuiteNotificationRegistrar.swift'), 'utf8');
  const iosIdentity = fs.readFileSync(path.join(ios, 'NativeDeviceIdentity.swift'), 'utf8');
  const iosDelegate = fs.readFileSync(path.join(ios, 'AppDelegate.swift'), 'utf8');

  assert.ok(server.includes('/api/notifications/native/acknowledge'));
  assert.ok(server.includes('NESS-SUITE-NATIVE-PUSH-ACK-v1'));
  assert.ok(server.includes("ack_type not in {\"received\", \"opened\"}"));
  assert.ok(server.includes('application_callback_only'));
  assert.ok(server.includes('ness_native_suite_notification_receipts'));
  assert.ok(server.includes("event[\"state\"] not in {\"sending\", \"provider_accepted\"}"));
  assert.ok(androidIdentity.includes('NESS-SUITE-NATIVE-PUSH-ACK-v1'));
  assert.ok(androidRegistrar.includes('/api/notifications/native/acknowledge'));
  assert.ok(androidRegistrar.includes('ack_queue_v1'));
  assert.ok(androidRegistrar.includes('expires_at'));
  assert.ok(androidRegistrar.includes('error.statusCode != 429'));
  assert.ok(androidService.includes('acknowledge(this, service, eventId, expiresAt, "received")'));
  assert.ok(androidPresenter.includes('suite_notification_event_id'));
  assert.ok(androidMain.includes('acknowledge(this, service, suiteEventId, suiteExpiresAt, "opened")'));
  assert.ok(iosIdentity.includes('NESS-SUITE-NATIVE-PUSH-ACK-v1'));
  assert.ok(iosRegistrar.includes('/api/notifications/native/acknowledge'));
  assert.ok(iosRegistrar.includes('ness_suite_native_alerts_ack_queue_v1'));
  assert.ok(iosRegistrar.includes('expiresAt > Int64(Date().timeIntervalSince1970)'));
  assert.ok(iosRegistrar.includes('error.code != 429'));
  assert.ok(iosDelegate.includes('ackType: "received"'));
  assert.ok(iosDelegate.includes('ackType: "opened"'));
  assert.ok(!server.includes("state='device_presented'"));
});


test('consent withdrawal permanently suppresses queued service events before a later re-enable', () => {
  const root = path.resolve(import.meta.dirname, '../..');
  const server = fs.readFileSync(path.join(root, 'notifications.py'), 'utf8');
  assert.ok(server.includes('def _suppress_native_suite_services'));
  assert.ok(server.includes("last_error='service consent withdrawn'"));
  assert.ok(server.includes('def _native_suite_removed_services'));
  assert.ok(server.includes('return set(_ALLOWED_SERVICES)'));
  assert.ok(server.includes('suppressed_withdrawn_service_events'));
});

test('Native Suite receipt timestamps never synthesize received from opened', () => {
  const root = path.resolve(import.meta.dirname, '../..');
  const server = fs.readFileSync(path.join(root, 'notifications.py'), 'utf8');
  assert.ok(server.includes('def _native_suite_receipt_timestamps'));
  assert.ok(server.includes('received_at, opened_at = _native_suite_receipt_timestamps(ack_type, now)'));
});

test('expired business events are not extended into a one-second FCM/APNs request', () => {
  const root = path.resolve(import.meta.dirname, '../..');
  const server = fs.readFileSync(path.join(root, 'notifications.py'), 'utf8');
  assert.ok(server.includes('def _native_suite_remaining_ttl'));
  assert.ok(server.includes('if remaining_ttl <= 0:'));
  assert.ok(server.includes('outcome, status = "expired", None'));
});

test('operational reconciliation is explicit, privacy-safe and never calls push providers', () => {
  const root = path.resolve(import.meta.dirname, '../..');
  const ops = fs.readFileSync(path.join(root, 'native_suite_operations.py'), 'utf8');
  const cli = fs.readFileSync(path.join(root, 'scripts/native_suite_ops.py'), 'utf8');
  assert.ok(ops.includes('def diagnose_connection'));
  assert.ok(ops.includes('def reconcile_connection'));
  assert.ok(ops.includes('token_decryption_failed'));
  assert.ok(ops.includes('ambiguous_token_decryption_failures_mutated'));
  assert.ok(cli.includes('--apply requires --backup'));
  assert.ok(cli.includes('source.backup(target)'));
  assert.ok(!ops.includes('native_suite_push_delivery.send'));
});
