#!/usr/bin/env python3
# Creator - Michael McCLure
# Maintainer - 0hex01
# Email - inbox@primarymail.org
# stream-relay: one upstream conn from the encoder, fan-out to N listeners.
# Owns the client registry -> exact, instant listener count at COUNT_FILE.
# Injects ICY StreamTitle metadata (from VLC's MPRIS now-playing) for
# clients that request it (VLC, VLC mobile) - that's how they show the
# current song name. ICY is text-only; album art can't ride the stream.
import socket, threading, time, os, sys, re, subprocess, json, urllib.parse

UP_HOST, UP_PORT = '127.0.0.1', 8080
MOUNT   = '/0hex01.mp3'
PORT    = 8081
COUNT   = '/tmp/stream-listeners'
METAINT = 8192
GENHDR  = (b'HTTP/1.1 200 OK\r\nContent-Type: audio/mpeg\r\n'
           b'Cache-Control: no-cache, no-store\r\nicy-name: 0hex01 RADIO\r\n\r\n')

clients  = {}             # socket -> listener ip
meta_off = {}             # socket -> bytes since last metadata block
lock     = threading.Lock()
up_hdr   = [None]         # cached upstream response header block
title    = ['']           # current "Artist - Song" for ICY StreamTitle
STATUS   = {}             # /api/status cache: {"listeners":N,"active":str}

def nlisteners():
    # unique client IPs - a reconnecting listener's zombie conn
    # (cloudflared never propagates stream disconnects, bug #166)
    # collapses into the same IP instead of double-counting
    return len(set(clients.values()))

def setcount(n=None):
    try:
        with open(COUNT, 'w') as f:
            f.write(str(nlisteners() if n is None else n) + '\n')
    except OSError: pass

def client_ip(head, peer):
    for ln in head.lower().split(b'\r\n'):
        if ln.startswith(b'cf-connecting-ip:'):
            return ln.split(b':', 1)[1].strip().decode('latin1')
        if ln.startswith(b'x-forwarded-for:'):
            return ln.split(b':', 1)[1].split(b',')[0].strip().decode('latin1')
    return peer

def wants_meta(head):
    return b'icy-metadata: 1' in head.lower()

def resp_hdr(meta):
    h = up_hdr[0] or GENHDR
    if meta:
        h = h.rstrip(b'\r\n') + b'\r\nicy-metaint: %d\r\n\r\n' % METAINT
    return h

def metablock():
    t = title[0].encode('utf-8', 'replace').replace(b"'", b'')
    if not t:
        return b'\x00'
    s = b"StreamTitle='" + t + b"';"
    n = (len(s) + 15) // 16
    if n > 255: s, n = s[:255*16], 255
    return bytes([n]) + s.ljust(n*16, b'\0')

def read_http_head(c):
    buf = b''
    try:
        while b'\r\n\r\n' not in buf and len(buf) < 16384:
            d = c.recv(4096)
            if not d: return None
            buf += d
    except OSError:
        return None
    return buf.split(b'\r\n\r\n', 1)[0] + b'\r\n\r\n'

def serve():
    ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind(('0.0.0.0', PORT))
    ls.listen(64)
    while True:
        c, peer = ls.accept()
        c.settimeout(5)
        head = read_http_head(c)
        if not head:
            c.close(); continue
        try:
            path = head.split(b'\r\n', 1)[0].split(b' ')[1].decode('latin1').split('?', 1)[0]
        except (IndexError, UnicodeDecodeError):
            path = ''
        if path != MOUNT:
            try:
                c.sendall(b'HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
            except OSError: pass
            c.close(); continue
        meta = wants_meta(head)
        try:
            c.sendall(resp_hdr(meta))
        except OSError:
            c.close(); continue
        with lock:
            clients[c] = client_ip(head, peer[0])
            if meta:
                meta_off[c] = 0
            setcount()

def send_chunk(c, d):
    # for metaint clients: splice a StreamTitle block every METAINT bytes
    if c not in meta_off:
        c.sendall(d); return
    buf = d
    while buf:
        room = METAINT - meta_off[c]
        part = buf[:room]
        c.sendall(part)
        meta_off[c] += len(part)
        buf = buf[len(part):]
        if meta_off[c] == METAINT:
            c.sendall(metablock())
            meta_off[c] = 0

def upstream():
    while True:
        try:
            u = socket.create_connection((UP_HOST, UP_PORT), 5)
            u.settimeout(None)
            u.sendall(b'GET %s HTTP/1.0\r\nIcy-MetaData: 0\r\n\r\n' % MOUNT.encode())
            h = read_http_head(u)
            if not h or b' 200' not in h.split(b'\r\n', 1)[0]:
                u.close(); time.sleep(2); continue
            up_hdr[0] = h
            while True:
                d = u.recv(8192)
                if not d: break
                dead = []
                with lock:
                    for c in clients:
                        try:
                            c.settimeout(3)
                            send_chunk(c, d)
                        except OSError:
                            dead.append(c)
                    for c in dead:
                        clients.pop(c, None)
                        meta_off.pop(c, None)
                    if dead:
                        setcount()
                for c in dead:
                    try: c.close()
                    except OSError: pass
            u.close()
        except OSError:
            pass
        time.sleep(2)   # encoder not up yet / dropped; retry

def mpris_meta():
    # current track from the GUI VLC window via MPRIS/DBus
    # -> (title, artist, art_path) ; ('','','') when nothing reports
    dests = []
    try:
        pid = open('/tmp/stream-gui.pid').read().strip()
        if pid: dests.append('org.mpris.MediaPlayer2.vlc.instance' + pid)
    except OSError: pass
    dests.append('org.mpris.MediaPlayer2.vlc')
    for dest in dests:
        try:
            out = subprocess.run(
                ['gdbus', 'call', '--session', '--dest', dest,
                 '--object-path', '/org/mpris/MediaPlayer2',
                 '--method', 'org.freedesktop.DBus.Properties.Get',
                 'org.mpris.MediaPlayer2.Player', 'Metadata'],
                capture_output=True, text=True, timeout=3).stdout
            m = re.search(r"xesam:title':\s*<'([^']*)'", out)
            a = re.search(r"xesam:artist':\s*<\['([^']*)'", out)
            u = re.search(r"mpris:artUrl':\s*<'file://([^']*)'", out)
            if m:
                art = urllib.parse.unquote(u.group(1)) if u else ''
                return m.group(1), (a.group(1) if a else ''), art
        except (OSError, subprocess.SubprocessError):
            pass
    return '', '', ''

KEYFILE = os.path.expanduser('~/.neocities-key')

def nc_upload(name, path_or_bytes, ctype):
    try:
        data = path_or_bytes if isinstance(path_or_bytes, bytes) else open(path_or_bytes, 'rb').read()
    except OSError:
        return
    try:
        subprocess.run(
            ['curl', '-sS', '--max-time', '15',
             '-H', 'Authorization: Bearer ' + open(KEYFILE).read().strip(),
             '-F', '%s=@-;type=%s' % (name, ctype),
             'https://neocities.org/api/upload'],
            input=data, timeout=20, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass

def publish_np(t, a, art):
    # static-host now-playing: json + cover upload, page polls the json
    if not os.path.exists(KEYFILE):
        return
    artname = ''
    if art and os.path.exists(art):
        try:
            magic = open(art, 'rb').read(4)
            ext = 'jpg' if magic[:2] == b'\xff\xd8' else \
                  'png' if magic[:4] == b'\x89PNG' else ''
            if ext:
                artname = 'cover.' + ext
                nc_upload(artname, art, 'image/' + ('jpeg' if ext == 'jpg' else 'png'))
        except OSError:
            pass
    j = ('{"title":%s,"artist":%s,"art":%s,"v":%d}' %
         (json.dumps(t), json.dumps(a), json.dumps(artname), int(time.time())))
    nc_upload('nowplaying.json', j.encode(), 'application/json')

def watch_title():
    last = None
    while True:
        try:
            t, a, art = mpris_meta()
            disp = (a + ' - ' + t) if a and t else (t or a)
            if disp != title[0]:
                title[0] = disp
            if (t, a, art) != last:
                last = (t, a, art)
                publish_np(t, a, art)
        except Exception:
            pass
        time.sleep(2)

setcount(0)
threading.Thread(target=upstream, daemon=True).start()
threading.Thread(target=watch_title, daemon=True).start()
serve()
