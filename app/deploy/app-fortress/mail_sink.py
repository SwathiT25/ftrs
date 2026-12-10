"""Tiny SMTP sink for the test instance: accepts every message on :1025 and appends it to /data/mail.jsonl (no relay, nothing leaves).
Supports EHLO/HELO, MAIL, RCPT, DATA, RSET, NOOP, QUIT; STARTTLS/AUTH are not offered, so a client that insists on them fails (the app's mailers
use plain SMTP when the port is not 465/587 TLS-required)."""
import json, socketserver, time

class H(socketserver.StreamRequestHandler):
    def reply(self, s): self.wfile.write((s + "\r\n").encode()); self.wfile.flush()
    def handle(self):
        self.reply("220 fc-mail-sink ready"); frm, rcpt = "", []
        while True:
            line = self.rfile.readline()
            if not line: return
            c = line.decode("utf-8", "replace").strip(); u = c.upper()
            if u.startswith(("EHLO", "HELO")): self.reply("250 fc-mail-sink")
            elif u.startswith("MAIL FROM"): frm, rcpt = c[10:].strip(), []; self.reply("250 ok")
            elif u.startswith("RCPT TO"): rcpt.append(c[8:].strip()); self.reply("250 ok")
            elif u == "DATA":
                self.reply("354 end with <CRLF>.<CRLF>"); body = []
                while True:
                    l = self.rfile.readline().decode("utf-8", "replace")
                    if l in ("", ".\r\n", ".\n"): break
                    body.append(l[1:] if l.startswith("..") else l)
                with open("/data/mail.jsonl", "a") as f:
                    f.write(json.dumps({"ts": time.time(), "from": frm, "to": rcpt, "data": "".join(body)}) + "\n")
                self.reply("250 queued")
            elif u == "RSET": frm, rcpt = "", []; self.reply("250 ok")
            elif u == "NOOP": self.reply("250 ok")
            elif u == "QUIT": self.reply("221 bye"); return
            else: self.reply("502 not supported")

class S(socketserver.ThreadingTCPServer):
    allow_reuse_address = True; daemon_threads = True

if __name__ == "__main__":
    with S(("0.0.0.0", 1025), H) as s: s.serve_forever()
