NTA — everything in one folder
==============================
NTA_all_changes.patch   every change of the latest update in one file (patch -p1 < NTA_all_changes.patch)
NTA/        the full project (backend + frontend + rebuilt frontend/build)
preview/    screenshots of the Classic NOC look (made with sample data)

Run it
  1. backend/.env : put a real SMTP account (SMTP_HOST, SMTP_USERNAME, SMTP_PASSWORD, ALERT_EMAIL_FROM)
                    and PUBLIC_URL=http://your-dns-or-ip:5000
  2. cd NTA/backend && pip install -r requirements.txt && python app.py
  3. open http://localhost:5000
  (only if you change the UI: cd NTA/frontend && npm install && npm run build)

What was added (details in NTA/CHANGES.md)
  - Auto-assign every ticket + "Assign N unassigned" button (Tickets tab, Overview panel)
  - Owner review page (Ownership tab): issues on an owner's devices, who got the mail, mail log, Send mail / Retry
  - Mail delivery fix (.env SMTP_USERNAME / SMTP_PASSWORD / ALERT_EMAIL_* names now work)
  - Classic NOC theme + left group panels on the Overview
  - Fast2SMS SMS provider (backend/.env: SMS_PROVIDER=fast2sms, FAST2SMS_API_KEY, FAST2SMS_ROUTE=q; needs a 100 INR recharge)
  - BGP / OSPF / LLDP tickets raised on the first bad reading (10 s routing check + instant syslog), OSPF check fixed, LLDP check added
  - Redesigned ticket-assignment email (preview/assignment_email.png)
  - Protocol blind spots closed: IS-IS/LDP/BFD/route table, never-up neighbors, sub-10s flaps, silent devices (CHANGES.md top section)
  - Copy buttons work on http:// pages
Tests: python NTA/backend/tests_protocols.py  and python NTA/backend/tests_rotation.py   and   python NTA/backend/tests_dedupe.py
