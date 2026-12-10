import os, json, time, psycopg2
os.environ["ADSB_ALERT_EMAIL_DEFAULT"]="false"
from adsb_backend import alert_delivery as ad, alert_config as ac
S="flight_tracking_adsb"
sent=[]
ad.send_mail=lambda cfg,to,subj,h,p:(sent.append((to,subj,p)) or "sent"); ad.time.sleep=lambda *_:None
FAKE={900001:{"id":900001,"email":"a.user@test.invalid","name":"A","role":"user","active":True,"phone":""},
      900002:{"id":900002,"email":"b.user@test.invalid","name":"B","role":"user","active":True,"phone":""},
      900003:{"id":900003,"email":"c.newuser@test.invalid","name":"C","role":"user","active":True,"phone":""}}
ac.platform_users=lambda force=False: FAKE
c=psycopg2.connect(os.environ["ADSB_DATABASE_URL"]); cur=c.cursor(); ids=[]
from adsb_backend import alert_config_schema as sch
sch.apply_sync(cur); c.commit()
def q(sql,args=()): cur.execute(sql,args)
# configuration: A wants everything except RULE-009; B has e-mail OFF but one approved extra address; C (new) turned MIL-001 off
q(f"INSERT INTO {S}.alert_channel_prefs (user_id,email_enabled) VALUES (900001,TRUE),(900002,FALSE),(900003,TRUE)")
q(f"INSERT INTO {S}.alert_subscriptions (user_id,rule_code,enabled,set_by) VALUES (900001,'RULE-009',FALSE,'user'),(900003,'MIL-001',FALSE,'user')")
q(f"INSERT INTO {S}.alert_extra_emails (user_id,email,status) VALUES (900002,'b.extra@test.invalid','approved'),(900002,'b.pending@test.invalid','pending_approval')")
ins=f"""INSERT INTO {S}.flight_anomalies (hex,callsign,anomaly_type,severity_level,description,detected_lat,detected_lon,rule_triggered,rule_parameters,alert_notified,detected_at)
        VALUES (%s,%s,%s,'high',%s,10,20,%s,%s,%s,NOW()) RETURNING id"""
def alert(hexv,cs,atype,desc,rt,params,notified=False):
    q(ins,(hexv,cs,atype,desc,rt,json.dumps(params),notified)); ids.append(cur.fetchone()[0]); return ids[-1]
alert("zzsc01","SCEN1","military_cross_border","scenario shared MIL-001 (legacy loop already flagged it)","rule_mil-001",{"rule_code":"MIL-001"},notified=True)
alert("zzsc02","SCEN2","circling_pattern","scenario shared RULE-009","RULE-009",{"live_path_rule":True})
alert("zzsc03","SCEN3","zone_alert","scenario private to A","ZONE-9",{"audience":"private","owner":"a.user@test.invalid","zone_rule_id":9})
c.commit()
try:
    ad.start_backlog_guard.__doc__
    st=ad.run_cycle(c,hex_like="zzsc%")
    by={}
    for to,subj,p in sent: by.setdefault(to,[]).append(p)
    def codes(to): return sorted({k for k in ("MIL-001","RULE-009","ZONE-9") for p in by.get(to,[]) if k in p})
    print("stats:",st)
    for who,to in (("A  (all but RULE-009)","a.user@test.invalid"),("B  (email off, 1 approved extra)","b.extra@test.invalid"),("B  pending extra","b.pending@test.invalid"),("B  account address","b.user@test.invalid"),("C  new user (MIL-001 off)","c.newuser@test.invalid")):
        print(f"{who:36s} -> {codes(to) if to in by else 'no mail'}")
    # a user changes selection later: only that user is affected
    q(f"UPDATE {S}.alert_subscriptions SET enabled=TRUE WHERE user_id=900001 AND rule_code='RULE-009'"); c.commit()
    sent.clear(); alert("zzsc04","SCEN4","circling_pattern","second RULE-009 after A changed selection","RULE-009",{"live_path_rule":True}); c.commit()
    ad.run_cycle(c,hex_like="zzsc%"); by={}
    for to,subj,p in sent: by.setdefault(to,[]).append(p)
    print("after A re-enables RULE-009 ->", {to:codes(to) for to in sorted(by)})
    q(f"SELECT count(*) FROM {S}.alert_delivered WHERE anomaly_id = ANY(%s)",(ids,)); print("delivery records written:",cur.fetchone()[0],"of",len(ids))
finally:
    c.rollback(); cur=c.cursor()
    cur.execute(f"DELETE FROM {S}.sent_alerts_log WHERE anomaly_id = ANY(%s)",(ids,)); cur.execute(f"DELETE FROM {S}.alert_delivered WHERE anomaly_id = ANY(%s)",(ids,))
    cur.execute(f"DELETE FROM {S}.flight_anomalies WHERE id = ANY(%s)",(ids,))
    for t in ("alert_channel_prefs","alert_subscriptions","alert_extra_emails"): cur.execute(f"DELETE FROM {S}.{t} WHERE user_id IN (900001,900002,900003)")
    c.commit(); print("cleaned up")
