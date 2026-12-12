import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(fileURLToPath(new URL('../../', import.meta.url)));
const source = await readFile(resolve(root, 'static/js/voip-conference-media.js'), 'utf8');

function makeHarness({ publish = true, sdkPresent = true, native = false, audioPlaybackDenied = false, permissionDelayMs = 0, secureContext = true, microphoneApi = true, remoteBeforeConnect = [] } = {}) {
  const calls = [];
  const events = [];
  let roomRef = null;
  let tokenGeneration = 4;
  class FakeRoom {
    constructor(options) {
      this.options = options;
      this.handlers = new Map();
      this.localParticipant = {
        identity: 'nessp_testopaqueidentity',
        permissions: { canPublish: false, canSubscribe: false, canPublishData: false, canPublishSources: [] },
        microphoneEnabled: false,
        async setMicrophoneEnabled(enabled, constraints) {
          events.push(enabled ? 'microphone_publish' : 'microphone_unpublish');
          this.microphoneEnabled = Boolean(enabled);
          this.lastConstraints = constraints || null;
        },
      };
      this.canPlaybackAudio = !audioPlaybackDenied;
      this.audioPlaybackDenied = audioPlaybackDenied;
      this.remoteParticipants = new Map(remoteBeforeConnect.map((participant) => [participant.identity, participant]));
      roomRef = this;
    }
    on(name, callback) { this.handlers.set(name, callback); }
    async connect(url, token, options) {
      this.connectArgs = { url, token, options };
    }
    async disconnect() {
      const callback = this.handlers.get('disconnected');
      if (callback) callback();
    }
    async startAudio() {
      this.audioStarted = true;
      if (this.audioPlaybackDenied) throw new Error('autoplay blocked');
    }
  }
  const window = {
    isSecureContext: secureContext,
    RTCPeerConnection: class FakeRTCPeerConnection {},
    setTimeout,
    clearTimeout,
    addEventListener() {},
    NessVoiceConferenceApi: {
      ready: () => true,
      async post(path, payload, options) {
        calls.push({ path, payload, options });
        if (path.endsWith('/token')) return {
          success: true, provider: 'livekit', url: 'wss://media.example.test',
          room: 'nessc_opaque', identity: 'nessp_testopaqueidentity',
          token: 'header.payload.signature-token-value', media_generation: tokenGeneration,
          expires_at: 1893456000,
        };
        if (path.endsWith('/authorize')) {
          const applyPermissions = () => {
            if (roomRef) roomRef.localParticipant.permissions = {
              canPublish: publish, canSubscribe: true, canPublishData: false,
              canPublishSources: publish ? ['microphone'] : [],
            };
            events.push('local_permissions_applied');
          };
          if (permissionDelayMs > 0) setTimeout(applyPermissions, permissionDelayMs);
          else applyPermissions();
          return { success: true, authorized: true,
            permissions: { can_publish: publish, can_subscribe: true, can_publish_data: false,
              can_publish_sources: publish ? ['microphone'] : [] } };
        }
        throw new Error(`unexpected API path: ${path}`);
      },
    },
  };
  if (sdkPresent) {
    window.LivekitClient = {
      Room: FakeRoom,
      RoomEvent: {
        TrackPublished: 'trackPublished', TrackSubscriptionFailed: 'trackSubscriptionFailed',
        TrackSubscribed: 'trackSubscribed', TrackUnsubscribed: 'trackUnsubscribed',
        ParticipantDisconnected: 'participantDisconnected',
        ParticipantPermissionsChanged: 'participantPermissionsChanged',
        Reconnecting: 'reconnecting', Reconnected: 'reconnected',
        AudioPlaybackStatusChanged: 'audioPlaybackChanged', Disconnected: 'disconnected',
      },
      Track: { Kind: { Audio: 'audio' } },
    };
  }
  if (native) {
    window.NessSuiteNativeBridge = {
      platform: 'android',
      async startConferenceMediaSession() {
        events.push('native_fgs_start');
        return { success: true, state: 'start_requested' };
      },
      async renewConferenceMediaSession() {
        events.push('native_fgs_confirm');
        return { success: true, state: 'active' };
      },
      async stopConferenceMediaSession() {
        events.push('native_fgs_stop');
        return { success: true, state: 'stop_requested' };
      },
    };
  }
  const document = {
    getElementById() { return null; },
    addEventListener() {},
    createElement() { return { dataset: {}, setAttribute() {}, play: async () => {}, pause() {}, remove() {} }; },
  };
  const context = vm.createContext({
    window, document,
    navigator: { mediaDevices: microphoneApi ? { getUserMedia: async () => {
      events.push('microphone_permission_probe');
      return { getTracks: () => [{ stop() { events.push('permission_probe_stop'); } }] };
    } } : {} },
    setTimeout, clearTimeout, console, Promise, Map, Object, Boolean, Number, String, Date,
  });
  vm.runInContext(source, context, { filename: 'voip-conference-media.js' });
  return { controller: window.NessVoiceConferenceMedia, calls, events, get room() { return roomRef; },
    setTokenGeneration(value) { tokenGeneration = value; }, window };
}

test('LiveKit group join uses server-disabled bootstrap and never auto-enables microphone', async () => {
  const h = makeHarness({ publish: true });
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  assert.equal(h.controller.state.connected, true);
  assert.equal(h.room.connectArgs.options.autoSubscribe, false);
  assert.equal(h.room.localParticipant.microphoneEnabled, false);
  assert.equal(h.controller.state.microphoneEnabled, false);
  assert.equal(h.controller.state.canPublish, true);
  assert.deepEqual(Array.from(h.controller.state.allowedPublishSources), ['microphone']);
  assert.equal(h.calls.filter((call) => call.path.endsWith('/authorize')).length, 1);
});


test('PWA subscribes to already-published remote audio only after NESS authorization', async () => {
  const subscribed = [];
  const audio = { kind: 'audio', isSubscribed: false, isDesired: false,
    setSubscribed(value) { subscribed.push(['audio', value]); this.isDesired = value; } };
  const video = { kind: 'video', isSubscribed: false, isDesired: false,
    setSubscribed(value) { subscribed.push(['video', value]); this.isDesired = value; } };
  const participant = { identity: 'nessp_remote', trackPublications: new Map([['a', audio], ['v', video]]) };
  const h = makeHarness({ publish: false, remoteBeforeConnect: [participant] });
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  assert.deepEqual(subscribed, [['audio', true]]);
  assert.equal(h.controller.state.canPublish, false);
  assert.equal(h.controller.state.canSubscribe, true);
});

test('newly published remote audio is subscribed without subscribing to video', async () => {
  const h = makeHarness({ publish: false });
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  const requests = [];
  const audio = { kind: 'audio', isSubscribed: false, isDesired: false,
    setSubscribed(value) { requests.push(value); this.isDesired = value; } };
  const video = { kind: 'video', isSubscribed: false, isDesired: false,
    setSubscribed(value) { requests.push(`video:${value}`); this.isDesired = value; } };
  const participant = { identity: 'nessp_remote' };
  h.room.handlers.get('trackPublished')(audio, participant);
  h.room.handlers.get('trackPublished')(video, participant);
  assert.deepEqual(requests, [true]);
});

test('client waits for permission propagation before declaring the room connected', async () => {
  const h = makeHarness({ publish: true, permissionDelayMs: 120 });
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  assert.equal(h.controller.state.connected, true);
  assert.ok(h.events.includes('local_permissions_applied'));
  assert.deepEqual(h.room.localParticipant.permissions.canPublishSources, ['microphone']);
});

test('insecure context and missing getUserMedia fail before requesting a media token', async () => {
  const insecure = makeHarness({ secureContext: false });
  await assert.rejects(insecure.controller.connect('conference_1234567890123456'), /secure HTTPS/i);
  assert.equal(insecure.calls.length, 0);
  const noMicrophone = makeHarness({ microphoneApi: false });
  await assert.rejects(noMicrophone.controller.connect('conference_1234567890123456'), /does not support the audio features needed for group calls/i);
  assert.equal(noMicrophone.calls.length, 0);
});

test('unsafe camera or screen-share permission response is rejected before audio connects', async () => {
  const h = makeHarness({ publish: true });
  const originalPost = h.window.NessVoiceConferenceApi.post;
  h.window.NessVoiceConferenceApi.post = async (path, payload, options) => {
    if (path.endsWith('/authorize')) return { success: true, authorized: true,
      permissions: { can_publish: true, can_subscribe: true, can_publish_data: false,
        can_publish_sources: ['camera', 'microphone'] } };
    return originalPost(path, payload, options);
  };
  await assert.rejects(h.controller.connect('conference_1234567890123456'), /not strictly audio-only/i);
  assert.equal(h.controller.state.connected, false);
  assert.equal(h.room.localParticipant.microphoneEnabled, false);
});

test('listener can explicitly enable speaker playback after autoplay is blocked', async () => {
  const h = makeHarness({ publish: false, audioPlaybackDenied: true });
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  assert.equal(h.controller.state.connected, true);
  assert.equal(h.controller.state.audioPlaybackReady, false);
  assert.equal(h.controller.state.canPublish, false);
  h.room.audioPlaybackDenied = false;
  h.room.canPlaybackAudio = true;
  await h.controller.enableSpeakerAudio();
  assert.equal(h.controller.state.audioPlaybackReady, true);
  assert.equal(h.room.localParticipant.microphoneEnabled, false);
  assert.equal(h.calls.filter((call) => call.path.endsWith('/authorize')).length, 1);
  const template = await readFile(resolve(root, 'templates/voip.html'), 'utf8');
  assert.match(template, /id="conference-media-speaker"/);
});

test('speaker mic is enabled only after a fresh NESS authorization action', async () => {
  const h = makeHarness({ publish: true });
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  await h.controller.toggleMicrophone();
  assert.equal(h.room.localParticipant.microphoneEnabled, true);
  assert.equal(h.room.localParticipant.lastConstraints.echoCancellation, true);
  assert.equal(h.calls.filter((call) => call.path.endsWith('/authorize')).length, 2);
  await h.controller.toggleMicrophone();
  assert.equal(h.room.localParticipant.microphoneEnabled, false);
});

test('browser-installed PWA publishes through WebRTC without an Android bridge or native service', async () => {
  const h = makeHarness({ publish: true, native: false });
  assert.equal(Boolean(h.window.NessSuiteNativeBridge), false);
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  await h.controller.toggleMicrophone();
  assert.equal(h.room.localParticipant.microphoneEnabled, true);
  assert.equal(h.events.includes('native_fgs_start'), false);
  assert.equal(h.events.includes('native_fgs_confirm'), false);
  assert.equal(h.calls.filter((call) => call.path.endsWith('/authorize')).length, 2);
});

test('listener cannot publish even when microphone button is invoked directly', async () => {
  const h = makeHarness({ publish: false });
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  await assert.rejects(h.controller.toggleMicrophone(), /not granted|muted/i);
  assert.equal(h.room.localParticipant.microphoneEnabled, false);
});

test('missing local SDK fails closed before obtaining a media token', async () => {
  const h = makeHarness({ sdkPresent: false });
  await assert.rejects(h.controller.connect('conference_1234567890123456'), /Group audio is temporarily unavailable/i);
  assert.equal(h.calls.length, 0);
  assert.equal(h.controller.state.connected, false);
});

test('Android microphone is never published before its foreground lease is confirmed', async () => {
  const h = makeHarness({ publish: true, native: true });
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  await h.controller.toggleMicrophone();
  assert.ok(h.events.indexOf('microphone_permission_probe') < h.events.indexOf('native_fgs_start'));
  assert.ok(h.events.indexOf('permission_probe_stop') < h.events.indexOf('native_fgs_start'));
  assert.ok(h.events.indexOf('native_fgs_confirm') < h.events.indexOf('microphone_publish'));
  assert.equal(h.room.localParticipant.microphoneEnabled, true);
  await h.controller.toggleMicrophone();
  assert.equal(h.room.localParticipant.microphoneEnabled, false);
});

test('Android foreground startup failure leaves microphone unpublished', async () => {
  const h = makeHarness({ publish: true, native: true });
  h.window.NessSuiteNativeBridge.renewConferenceMediaSession = async () => ({ success: false, state: 'inactive' });
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  await assert.rejects(h.controller.toggleMicrophone(), /foreground microphone service did not confirm/i);
  assert.equal(h.room.localParticipant.microphoneEnabled, false);
  assert.equal(h.controller.state.microphoneEnabled, false);
  assert.equal(h.events.includes('microphone_publish'), false);
});


test('permission revocation immediately disables an already-open microphone', async () => {
  const h = makeHarness({ publish: true });
  await h.controller.connect('conference_1234567890123456', { mediaGeneration: 4 });
  await h.controller.toggleMicrophone();
  assert.equal(h.room.localParticipant.microphoneEnabled, true);
  h.room.localParticipant.permissions = { canPublish: false, canSubscribe: true, canPublishData: false };
  h.room.handlers.get('participantPermissionsChanged')({}, h.room.localParticipant);
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(h.room.localParticipant.microphoneEnabled, false);
  assert.equal(h.controller.state.microphoneEnabled, false);
});

test('media epoch rotation reconnects with fresh credentials and keeps microphone off', async () => {
  const h = makeHarness({ publish: true });
  const conferenceId = 'conference_1234567890123456';
  await h.controller.connect(conferenceId, { mediaGeneration: 4 });
  h.setTokenGeneration(5);
  await h.controller.onState({
    conference: { conference_id: conferenceId, state: 'live', media_generation: 5, media_available: true },
    member: { member_state: 'active', role: 'speaker', is_muted: false },
  });
  assert.equal(h.controller.state.connected, true);
  assert.equal(h.controller.state.generation, 5);
  assert.equal(h.controller.state.microphoneEnabled, false);
  assert.equal(h.room.localParticipant.microphoneEnabled, false);
  assert.equal(h.calls.filter((call) => call.path.endsWith('/token')).length, 2);
});

test('unavailable SFU state disconnects every participant and resumes only after NESS readiness', async () => {
  const h = makeHarness({ publish: true });
  const conferenceId = 'conference_1234567890123456';
  await h.controller.connect(conferenceId, { mediaGeneration: 4 });
  assert.equal(h.controller.state.connected, true);

  await h.controller.onState({
    conference: { conference_id: conferenceId, state: 'live', media_generation: 5, media_available: false },
    member: { member_state: 'active', role: 'speaker', is_muted: false },
  });
  assert.equal(h.controller.state.connected, false);
  assert.equal(h.controller.mediaAvailable, false);
  assert.equal(h.controller.state.microphoneEnabled, false);
  assert.equal(h.calls.filter((call) => call.path.endsWith('/token')).length, 1);

  h.setTokenGeneration(5);
  await h.controller.onState({
    conference: { conference_id: conferenceId, state: 'live', media_generation: 5, media_available: true },
    member: { member_state: 'active', role: 'speaker', is_muted: false },
  });
  assert.equal(h.controller.state.connected, true);
  assert.equal(h.controller.state.generation, 5);
  assert.equal(h.controller.state.microphoneEnabled, false);
  assert.equal(h.calls.filter((call) => call.path.endsWith('/token')).length, 2);
});

test('background Android media heartbeat re-reads authoritative NESS state', async () => {
  const source = await readFile(resolve(root, 'static/js/voip-conferences.js'), 'utf8');
  assert.match(source, /mediaConnected && document\.hidden\) refreshActiveRoom\(false\)\.catch\(\(\) => \{\}\)/);
  assert.match(source, /media\.renewNativeLease\(\)\.catch\(\(\) => \{\}\)/);
});

test('membership authority failure disconnects audio and waits for a fresh ready state', async () => {
  const h = makeHarness({ publish: true });
  const conferenceId = 'conference_1234567890123456';
  await h.controller.connect(conferenceId, { mediaGeneration: 4 });
  await h.controller.toggleMicrophone();
  await h.controller.suspendForAuthorityFailure('authority_unavailable');
  assert.equal(h.controller.state.connected, false);
  assert.equal(h.controller.state.microphoneEnabled, false);
  assert.equal(h.room.localParticipant.microphoneEnabled, false);
  assert.equal(h.calls.filter((call) => call.path.endsWith('/token')).length, 1);

  h.setTokenGeneration(4);
  await h.controller.onState({
    conference: { conference_id: conferenceId, state: 'live', media_generation: 4, media_available: false },
    member: { member_state: 'active', role: 'speaker', is_muted: false },
  });
  assert.equal(h.controller.state.connected, false);
  await h.controller.onState({
    conference: { conference_id: conferenceId, state: 'live', media_generation: 4, media_available: true },
    member: { member_state: 'active', role: 'speaker', is_muted: false },
  });
  assert.equal(h.controller.state.connected, true);
  assert.equal(h.controller.state.microphoneEnabled, false);
  assert.equal(h.calls.filter((call) => call.path.endsWith('/token')).length, 2);
});

test('heartbeat 401/403/404 resets session and all other failures fail-close media', async () => {
  const source = await readFile(resolve(root, 'static/js/voip-conferences.js'), 'utf8');
  assert.match(source, /await suspendMedia\(error\.status === 409 \? "session_conflict" : "authority_unavailable"\)/);
  assert.match(source, /error\.status === 401 \|\| error\.status === 403 \|\| error\.status === 404/);
  assert.match(source, /mediaController\.reset\(\)/);
  assert.match(source, /transient 429\/5xx\/network failure is fail-closed/);
  assert.match(source, /reconnect only after a fresh NESS room-state response reports ready/);
});

test('Android conference media host is private, microphone-typed and lease-bounded', async () => {
  const manifest = await readFile(resolve(root, 'native/android/app/src/main/AndroidManifest.xml'), 'utf8');
  const service = await readFile(resolve(root, 'native/android/app/src/main/java/network/privateness/nesssuite/NativeConferenceMediaSessionService.java'), 'utf8');
  const activity = await readFile(resolve(root, 'native/android/app/src/main/java/network/privateness/nesssuite/MainActivity.java'), 'utf8');
  assert.match(manifest, /android:name="android\.permission\.FOREGROUND_SERVICE_MICROPHONE"/);
  assert.match(manifest, /android:name="\.NativeConferenceMediaSessionService"[\s\S]*?android:exported="false"[\s\S]*?android:foregroundServiceType="microphone\|mediaPlayback"/);
  assert.match(service, /LEASE_MS = 60_000L/);
  assert.match(service, /API 29 predates FOREGROUND_SERVICE_TYPE_MICROPHONE/);
  assert.match(service, /permission\.RECORD_AUDIO/);
  assert.match(service, /START_NOT_STICKY/);
  assert.match(service, /hasActiveSession\(\)/);
  assert.match(service, /MainActivity\.onConferenceMediaLeaseExpired/);
  assert.match(activity, /startConferenceMediaSession/);
  assert.match(activity, /renewConferenceMediaSession/);
  assert.match(activity, /stopConferenceMediaSession/);
  assert.match(activity, /!NativeConferenceMediaSessionService\.hasActiveSession\(\)/);
  assert.match(activity, /onConferenceMediaLeaseExpired/);
});
