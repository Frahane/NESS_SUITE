import os, sqlite3, tempfile, time, unittest
from unittest.mock import patch
import native_push_delivery as delivery

class NativePushDeliveryTests(unittest.TestCase):
    def setUp(self):
        fd,self.path=tempfile.mkstemp(); os.close(fd)
        db=sqlite3.connect(self.path)
        db.executescript('''
        CREATE TABLE voip_identities(wallet_id TEXT PRIMARY KEY);
        CREATE TABLE voip_calls(call_id TEXT PRIMARY KEY,state TEXT,ringing_until TEXT);
        CREATE TABLE voip_push_outbox(event_id TEXT PRIMARY KEY,call_id TEXT,recipient_id TEXT,payload_json TEXT,expires_at REAL,state TEXT,attempts INTEGER DEFAULT 0,next_attempt_at REAL,created_at REAL,last_error TEXT);
        CREATE TABLE voip_native_devices(device_id TEXT PRIMARY KEY,wallet_id TEXT,platform TEXT,app_id TEXT,state TEXT,push_provider TEXT,push_token_ciphertext TEXT,push_token_hash TEXT);
        CREATE TABLE voip_native_push_delivery(event_id TEXT NOT NULL,device_id TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',attempts INTEGER NOT NULL DEFAULT 0,next_attempt_at REAL NOT NULL,updated_at REAL NOT NULL,last_status INTEGER,last_error TEXT,PRIMARY KEY(event_id,device_id));
        ''')
        now=time.time(); db.execute("INSERT INTO voip_identities VALUES('wallet')")
        from datetime import datetime, timezone, timedelta
        db.execute("INSERT INTO voip_calls VALUES('call','ringing',?)",((datetime.now(timezone.utc)+timedelta(seconds=35)).isoformat(),))
        db.execute("INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at) VALUES('event','call','wallet',?,?,'sent',0,?,?)",
                   (__import__('json').dumps({'type':'incoming_call','event_id':'event'}),now+10,now,now))
        db.execute("INSERT INTO voip_native_devices VALUES('device','wallet','android','com.privateness.nesssuite','active','fcm','cipher','hash')")
        db.commit(); db.close()
    def tearDown(self): os.unlink(self.path)
    def test_dispatches_native_target_independently_of_webpush_state(self):
        with patch.object(delivery,'_fcm_send',return_value=('accepted',200)) as send:
            delivery.dispatch_once(self.path,lambda c,d,p:'opaque-token')
        send.assert_called_once()
        db=sqlite3.connect(self.path)
        row=db.execute('SELECT state,attempts,last_status FROM voip_native_push_delivery').fetchone(); db.close()
        self.assertEqual(row,('accepted',1,200))
    def test_retries_transient_provider_failure_then_dead_letters(self):
        with patch.object(delivery,'_fcm_send',return_value=('retry',503)):
            delivery.dispatch_once(self.path,lambda c,d,p:'opaque-token')
        db=sqlite3.connect(self.path); row=db.execute('SELECT state,attempts FROM voip_native_push_delivery').fetchone()
        db.execute("UPDATE voip_native_push_delivery SET next_attempt_at=0"); db.commit(); db.close()
        self.assertEqual(row,('pending',1))
        with patch.object(delivery,'_fcm_send',return_value=('retry',503)):
            delivery.dispatch_once(self.path,lambda c,d,p:'opaque-token')
        db=sqlite3.connect(self.path); db.execute("UPDATE voip_native_push_delivery SET next_attempt_at=0"); db.commit(); db.close()
        with patch.object(delivery,'_fcm_send',return_value=('retry',503)):
            delivery.dispatch_once(self.path,lambda c,d,p:'opaque-token')
        db=sqlite3.connect(self.path); row=db.execute('SELECT state,attempts FROM voip_native_push_delivery').fetchone(); db.close()
        self.assertEqual(row,('dead',3))
    def test_expired_or_non_ringing_call_is_never_sent(self):
        db=sqlite3.connect(self.path); db.execute("UPDATE voip_calls SET state='cancelled'"); db.commit(); db.close()
        with patch.object(delivery,'_fcm_send') as send:
            delivery.dispatch_once(self.path,lambda c,d,p:'opaque-token')
        send.assert_not_called()
        db=sqlite3.connect(self.path); state=db.execute('SELECT state FROM voip_native_push_delivery').fetchone()[0]; db.close()
        self.assertEqual(state,'expired')
    def test_token_decryption_failure_does_not_leak_token_or_retry_forever(self):
        with patch.object(delivery,'_fcm_send') as send:
            delivery.dispatch_once(self.path,lambda c,d,p: (_ for _ in ()).throw(ValueError('bad ciphertext')))
        send.assert_not_called()
        db=sqlite3.connect(self.path); row=db.execute('SELECT state,last_error FROM voip_native_push_delivery').fetchone(); db.close()
        self.assertEqual(row,('pending','ValueError'))

    def test_apns_voip_is_never_used_for_call_stop_control(self):
        db=sqlite3.connect(self.path)
        db.execute("UPDATE voip_calls SET state='accepted'")
        db.execute("INSERT INTO voip_native_devices VALUES('ios-device','wallet','ios','network.privateness.nesssuite','active','apns_voip','cipher','ios-hash')")
        now=time.time()
        db.execute("INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at) VALUES('stop-event','call','wallet',?,?,'sent',0,?,?)",
                   (__import__('json').dumps({'type':'call_stopped','event_id':'stop-event','reason':'answered'}), now+25, now, now))
        db.commit(); db.close()
        with patch.object(delivery,'_apns_voip_send') as send:
            delivery.dispatch_once(self.path,lambda c,d,p: (_ for _ in ()).throw(AssertionError('should not decrypt token')))
        send.assert_not_called()
        db=sqlite3.connect(self.path)
        state=db.execute("SELECT state FROM voip_native_push_delivery WHERE event_id='stop-event' AND device_id='ios-device'").fetchone()[0]
        db.close()
        self.assertEqual(state,'suppressed')

    def test_apns_voip_remains_available_for_genuine_incoming_call(self):
        db=sqlite3.connect(self.path)
        db.execute("INSERT INTO voip_native_devices VALUES('ios-device','wallet','ios','network.privateness.nesssuite','active','apns_voip','cipher','ios-hash')")
        db.commit(); db.close()
        with patch.object(delivery,'_apns_voip_send',return_value=('accepted',200)) as send:
            delivery.dispatch_once(self.path,lambda c,d,p:'opaque-token')
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1]['type'],'incoming_call')
        # The 10-second dispatch-outbox window must not shorten the real
        # 35-second ringing deadline once the invitation has been dispatched.
        self.assertGreater(send.call_args.args[1]['expires_at'], int(time.time()) + 20)

if __name__=='__main__': unittest.main()
