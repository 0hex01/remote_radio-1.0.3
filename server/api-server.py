#!/usr/bin/env python3
# Creator - Michael McCLure
# Maintainer - 0hex01
# Email - inbox@primarymail.org
# API server for remote control of 0hex01 RADIO from Android app.
# Runs on port 8082 (separate from relay on 8081). Requires auth token.
# Commands: stream, stream-off, stream-micon, stream-micoff, stream-michp,
#           stream-nospk, stream-spk, stream-all, stream-phone, stream-micbt
# Playlist: add songs to VLC playlist, clear playlist, get current playlist.
import socket, threading, time, os, sys, subprocess, json, signal, hashlib, logging, re
import base64, urllib.request, urllib.parse, random
import xml.etree.ElementTree as ET
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import unquote, urlsplit
from gi.repository import Gio, GLib

PORT = 8082
TOKEN_FILE = os.path.expanduser('~/.remote-radio-token')
PID_FILE = '/tmp/remote-radio-api.pid'
VLC_PID_FILE = '/tmp/stream-gui.pid'
MUSIC_DIR = os.path.expanduser('~/Music')
MUSIC_ROOTS_FILE = os.path.expanduser('~/.config/mixer-2.1/music-roots.json')
SILENCE_FILE = Path('/tmp/stream-silence.wav')
LIVE_REMOTE_CUTOFF_FILE = '/tmp/0hex01-live-remote-cutoff'
AUDIO_EXTENSIONS = {'.mp3', '.wav', '.flac', '.ogg', '.m4a', '.aac', '.wma', '.opus'}
MAX_TRACKS = 500
PLAYLIST_LOCK = threading.Lock()
PHONE_AUDIO_LOCK = threading.Lock()
PHONE_AUDIO = {'proc': None, 'last': 0.0}
# 'random' mode is implemented here, not in VLC: VLC's shuffle physically
# reorders the playlist, which scrambles what the window and the app show.
# api-side random keeps the queue order untouched and also gives a real
# "previous" = last played song via the history stack.
VLC_MODE = {'mode': 'order', 'history': []}
API_LOG_FILE = os.path.expanduser('~/.remote-radio-api.log')

B = '/home/user/CascadeProjects/0hex01-radio/bin'
commands = {
    'stream': f'{B}/stream',
    'stream-off': f'{B}/stream-off',
    'stream-micon': f'{B}/stream-micon',
    'stream-micoff': f'{B}/stream-micoff',
    'stream-michp': f'{B}/stream-michp',
    'stream-nospk': f'{B}/stream-nospk',
    'stream-spk': f'{B}/stream-spk',
    'stream-all': f'{B}/stream-all',
    'stream-phone': '/home/user/bin/stream-phone',
    'stream-micbt': '/home/user/bin/stream-micbt',
    'stream-monitor': '/home/user/CascadeProjects/0hex01-radio/bin/stream-monitor',
    'stream-headset': '/home/user/CascadeProjects/0hex01-radio/bin/stream-headset',
    'meet-mute': '/home/user/CascadeProjects/0hex01-radio/bin/meet-mute',
    'stream-firefox': '/home/user/CascadeProjects/0hex01-radio/bin/stream-firefox',
    'stream-gui': f'{B}/stream-gui',
}

def configure_logging():
    handler = logging.FileHandler(API_LOG_FILE, encoding='utf-8')
    os.chmod(API_LOG_FILE, 0o600)
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    logger = logging.getLogger('remote-radio-api')
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)


def get_token():
    try:
        return open(TOKEN_FILE).read().strip()
    except OSError:
        return None

def set_token(token):
    with open(TOKEN_FILE, 'w') as f:
        f.write(token)
    os.chmod(TOKEN_FILE, 0o600)

def generate_token():
    return hashlib.sha256(os.urandom(32)).hexdigest()[:32]

def is_active():
    return (os.path.exists('/tmp/stream-listeners')
            and not os.path.exists('/tmp/stream-standby'))

def get_status():
    try:
        count = int(open('/tmp/stream-listeners').read().strip())
    except OSError:
        count = 0
    active = is_active()
    return {'listeners': count, 'active': active}

def live_remote_cutoff():
    return os.path.exists(LIVE_REMOTE_CUTOFF_FILE)

def music_path(relative):
    if not isinstance(relative, str) or not relative or relative.startswith('/') or '\x00' in relative:
        raise ValueError('Invalid music path')
    if '..' in Path(relative).parts:
        raise ValueError('Invalid music path')
    root = Path(MUSIC_DIR).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Music path leaves the library')
    return path


def selected_music(selections):
    if not isinstance(selections, list) or not selections or len(selections) > MAX_TRACKS:
        raise ValueError('Select one or more songs or folders')
    files = []
    seen = set()
    root = Path(MUSIC_DIR).resolve()
    for entry in selections:
        if not isinstance(entry, dict) or entry.get('type') not in ('file', 'directory'):
            raise ValueError('Invalid selection')
        raw_path = entry.get('path')
        if isinstance(raw_path, str) and raw_path.startswith('/'):
            path = Path(raw_path).resolve()
            if entry['type'] == 'file':
                if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
                    raise ValueError('Not a supported audio file')
                candidates = [path]
            else:
                if not path.is_dir():
                    raise ValueError('Not a music folder')
                candidates = []
                for base, dirs, names in os.walk(path, followlinks=False):
                    dirs[:] = [name for name in dirs if not (Path(base) / name).is_symlink()]
                    for name in names:
                        item = Path(base) / name
                        if item.suffix.lower() in AUDIO_EXTENSIONS:
                            target = item.resolve()
                            if target.is_file() and target.is_relative_to(path):
                                candidates.append(target)
                                if len(candidates) > MAX_TRACKS:
                                    raise ValueError('Folder contains too many songs')
                candidates.sort(key=lambda item: str(item).casefold())
        else:
            path = music_path(raw_path)
            if entry['type'] == 'file':
                if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
                    raise ValueError('Not a supported audio file')
                candidates = [path]
            else:
                if not path.is_dir():
                    raise ValueError('Not a music folder')
                candidates = []
                for base, dirs, names in os.walk(path, followlinks=False):
                    dirs[:] = [name for name in dirs if not (Path(base) / name).is_symlink()]
                    for name in names:
                        item = Path(base) / name
                        if item.suffix.lower() in AUDIO_EXTENSIONS:
                            target = item.resolve()
                            if target.is_relative_to(root) and target.is_file():
                                candidates.append(target)
                                if len(candidates) > MAX_TRACKS:
                                    raise ValueError('Folder contains too many songs')
                candidates.sort(key=lambda item: str(item.relative_to(root)).casefold())
        for item in candidates:
            if item not in seen:
                seen.add(item)
                files.append(item)
                if len(files) > MAX_TRACKS:
                    raise ValueError('Select at most 500 songs')
    if not files:
        raise ValueError('No playable songs found')
    return files


class VlcPlayer:
    """Controls the stream VLC through its built-in Lua HTTP interface on
    :8090 (started by stream-mix with --extraintf http). The GUI window's
    playlist IS this playlist - same ids, same order - so what the app shows
    always matches the window. MPRIS TrackList is unreliable on VLC (dedup,
    phantom tracks, scrambled order)."""

    BASE = 'http://127.0.0.1:8090/requests/'

    def __init__(self):
        self.password = get_token()
        try:
            st = ET.fromstring(self.request('status.xml'))
        except Exception:
            raise RuntimeError('Special VLC playlist window is not running')

    def request(self, path, params=None):
        url = self.BASE + path
        if params:
            url += '?' + urllib.parse.urlencode(params)
        req = urllib.request.Request(url)
        cred = base64.b64encode((':' + self.password).encode()).decode()
        req.add_header('Authorization', 'Basic ' + cred)
        return urllib.request.urlopen(req, timeout=8).read()

    def command(self, **params):
        self.request('status.xml', params)

    @staticmethod
    def same_file(uri, file):
        return uri.startswith('file:') and Path(unquote(urlsplit(uri).path)).resolve() == file.resolve()

    def playlist(self):
        root = ET.fromstring(self.request('playlist.xml'))
        node = next((n for n in root.iter('node') if n.get('name') == 'Playlist'), None)
        items = []
        if node is not None:
            for leaf in node.findall('leaf'):
                items.append({'id': int(leaf.get('id')), 'name': leaf.get('name', ''),
                    'uri': leaf.get('uri', ''), 'current': leaf.get('current') == 'current'})
        return items

    def songs(self):
        return [i for i in self.playlist() if not self.same_file(i['uri'], SILENCE_FILE)]

    def status(self):
        st = ET.fromstring(self.request('status.xml'))
        songs = self.songs()
        current = next((i for i, s in enumerate(songs) if s['current']), -1)
        state = st.findtext('state', 'stopped')
        def num(tag):
            try:
                return float(st.findtext(tag) or 0)
            except ValueError:
                return 0.0
        return {'count': len(songs), 'tracks': [s['name'] for s in songs],
            'current': current,
            'playback': {'playing': 'Playing', 'paused': 'Paused',
                'stopped': 'Stopped'}.get(state, state),
            'position': num('time'), 'length': num('length'),
            # report VLC's actual shuffle state - matches the visible button
            'random': st.findtext('random', '0') in ('1', 'true')}

    def add(self, files, after_index=None):
        """append files at the end of the queue, or right after the
        highlighted track - enqueue is sequential so order always lands"""
        songs = self.songs()
        if after_index is not None and 0 <= int(after_index) < len(songs) - 1:
            # no mid-list insert in the HTTP api: enqueue at end, then move the
            # tail below the new files by re-queuing it
            tail = songs[int(after_index) + 1:]
            for item in tail:
                self.command(command='pl_delete', id=item['id'])
            for file in files:
                self.command(command='in_enqueue', input=file.as_uri())
            for item in tail:
                self.command(command='in_enqueue', input=item['uri'])
        else:
            for file in files:
                self.command(command='in_enqueue', input=file.as_uri())
        status = self.status()
        if status['count'] and (status['playback'] != 'Playing' or status['current'] < 0):
            return self.control('play')
        return status

    def replace(self, files):
        """clear everything except the silence keep-alive, queue the files
        in order, and start the first one"""
        VLC_MODE['history'].clear()
        for item in self.songs():
            self.command(command='pl_delete', id=item['id'])
        if not any(self.same_file(i['uri'], SILENCE_FILE)
                   for i in self.playlist()):
            if SILENCE_FILE.is_file():
                self.command(command='in_enqueue', input=SILENCE_FILE.as_uri())
        for file in files:
            self.command(command='in_enqueue', input=file.as_uri())
        first = self.songs()[0] if self.songs() else None
        if first:
            self.command(command='pl_play', id=first['id'])
        return self.status()

    def clear(self):
        VLC_MODE['history'].clear()
        for item in self.songs():
            self.command(command='pl_delete', id=item['id'])
        if not any(self.same_file(i['uri'], SILENCE_FILE)
                   for i in self.playlist()) and SILENCE_FILE.is_file():
            self.command(command='in_enqueue', input=SILENCE_FILE.as_uri())
        self.command(command='pl_stop')
        return self.status()

    def play_at(self, index):
        songs = self.songs()
        if index is None or not 0 <= int(index) < len(songs):
            raise ValueError('Invalid track index')
        self.command(command='pl_play', id=songs[int(index)]['id'])
        return self.status()

    def delete(self, index):
        songs = self.songs()
        if index is None or not 0 <= int(index) < len(songs):
            raise ValueError('Invalid track index')
        self.command(command='pl_delete', id=songs[int(index)]['id'])
        return self.status()

    def move(self, src, dst):
        songs = self.songs()
        n = len(songs)
        if src is None or dst is None or not (0 <= int(src) < n) or not (0 <= int(dst) < n):
            raise ValueError('Invalid move range')
        src, dst = int(src), int(dst)
        if src == dst:
            return self.status()
        before = next((s for s in songs if s.get('current')), None)
        if src < dst:
            item = songs[src]
            suffix = songs[dst + 1:]
            remove = [item] + suffix
            enqueue = [item] + suffix
        else:
            item = songs[src]
            middle = songs[dst:src]
            suffix = songs[src + 1:]
            remove = middle + [item] + suffix
            enqueue = [item] + middle + suffix
        for s in remove:
            self.command(command='pl_delete', id=s['id'])
        for s in enqueue:
            self.command(command='in_enqueue', input=s['uri'])
        after = self.songs()
        if before and not any(s.get('current') for s in after):
            same = next((s for s in after if s['uri'] == before['uri']), None)
            if same:
                self.command(command='pl_play', id=same['id'])
        return self.status()

    def control(self, action):
        if action == 'play':
            st = ET.fromstring(self.request('status.xml'))
            if st.findtext('state') != 'playing':
                self.command(command='pl_forceresume')
            # resume the loaded song; if VLC is only playing the silence
            # keep-alive (current < 0), start the first queued song
            status = self.status()
            if status['count'] and (status['playback'] != 'Playing' or status['current'] < 0):
                songs = self.songs()
                if songs:
                    self.command(command='pl_play', id=songs[0]['id'])
        elif action == 'pause':
            self.command(command='pl_forcepause')
        elif action == 'stop':
            self.command(command='pl_stop')
        elif action == 'next':
            if VLC_MODE['mode'] == 'random':
                songs = self.songs()
                cur = next((i for i, s in enumerate(songs) if s['current']), None)
                if songs:
                    if cur is not None:
                        VLC_MODE['history'].append(songs[cur]['id'])
                    choices = [i for i in range(len(songs)) if i != cur] or [0]
                    self.command(command='pl_play',
                                 id=songs[random.choice(choices)]['id'])
            else:
                self.command(command='pl_next')
        elif action == 'previous':
            # in random mode "last" means the song actually played before
            pid = VLC_MODE['history'].pop() if VLC_MODE['history'] else None
            if pid is not None and any(s['id'] == pid for s in self.songs()):
                self.command(command='pl_play', id=pid)
            else:
                self.command(command='pl_previous')
        elif action == 'queue':
            # jump to the first real song and play the queue from the top
            songs = self.songs()
            if songs:
                self.command(command='pl_play', id=songs[0]['id'])
        elif action in ('order', 'random'):
            want = action == 'random'
            VLC_MODE['mode'] = 'random' if want else 'order'
            VLC_MODE['history'].clear()
            # press the actual random button in VLC to match: pl_random is
            # a toggle so only fire it when the current state disagrees
            st = ET.fromstring(self.request('status.xml'))
            on = st.findtext('random', '0') in ('1', 'true')
            if on != want:
                self.command(command='pl_random')
        else:
            raise ValueError('Unknown playlist action')
        return self.status()


def broadcast_sink_available():
    try:
        result = subprocess.run(
            ['pactl', 'list', 'short', 'sinks'],
            capture_output=True, text=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return any(
        len(line.split()) > 1 and line.split()[1] == 'broadcast'
        for line in result.stdout.splitlines())


def playlist_player_if_available():
    try:
        return VlcPlayer()
    except (GLib.Error, RuntimeError, OSError, ValueError):
        return None


def ensure_streaming_player(force_on_air=False):
    if live_remote_cutoff() and not force_on_air:
        # Cutoff on: playlist actions must not clear standby or start the rig.
        # Only reuse an already-up player/sink; otherwise stay off until ON AIR.
        if os.path.exists('/tmp/stream-standby'):
            raise RuntimeError('Live remote cutoff is on')
        player = playlist_player_if_available()
        if player is not None and broadcast_sink_available():
            return player
        if broadcast_sink_available():
            subprocess.run(['/home/user/CascadeProjects/0hex01-radio/bin/stream-gui'],
                           timeout=40)
            player = playlist_player_if_available()
            if (player is not None and broadcast_sink_available()
                    and not os.path.exists('/tmp/stream-standby')):
                return player
        raise RuntimeError('Live remote cutoff is on')

    # Any real playlist action means we're going back on-air - clear the
    # standby flag set by a GUI disconnect.
    try:
        os.remove('/tmp/stream-standby')
    except OSError:
        pass
    player = playlist_player_if_available()
    if player is not None and broadcast_sink_available():
        return player

    # Rig up but the special VLC died? A real playlist action is an explicit
    # request to open it - go through stream-gui's locked single-spawn.
    if broadcast_sink_available():
        subprocess.run(['/home/user/CascadeProjects/0hex01-radio/bin/stream-gui'],
                       timeout=40)
        player = playlist_player_if_available()
        if player is None:
            raise RuntimeError('special VLC did not open')

    # Rig is down: start it through systemd so it runs alongside the
    # managed service instead of fighting it for ports/sinks.
    try:
        subprocess.Popen(
            ['systemctl', '--user', 'start', '0hex01-stream.service'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
    except OSError as error:
        raise RuntimeError('Could not start the stream service') from error

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        player = playlist_player_if_available()
        if player is not None and broadcast_sink_available():
            return player
        time.sleep(0.25)
    raise RuntimeError('Stream and special VLC player did not become ready')


def custom_music_roots():
    try:
        with open(MUSIC_ROOTS_FILE) as handle:
            roots = json.load(handle)
    except (OSError, ValueError):
        return []
    result = []
    seen = set()
    for root in (roots[:50] if isinstance(roots, list) else []):
        if not isinstance(root, dict):
            continue
        raw = root.get('path')
        if not isinstance(raw, str) or not raw.startswith('/'):
            continue
        path = os.path.realpath(raw)
        if path in seen or not os.path.isdir(path):
            continue
        seen.add(path)
        result.append({'name': root.get('name') or os.path.basename(path) or path,
                       'path': path})
    return result


def list_music(path=''):
    try:
        absolute = path.startswith('/')
        root = Path(path).resolve() if absolute else Path(MUSIC_DIR).resolve()
        target = root if not path or absolute else music_path(path)
        if not target.is_dir():
            raise ValueError('Directory not found')
        custom_roots = custom_music_roots() if not path else []
        custom_paths = {item['path'] for item in custom_roots}
        directories = []
        files = []
        for item in target.iterdir():
            resolved = item.resolve()
            if not resolved.is_relative_to(root):
                continue
            if item.is_dir():
                if not path and str(resolved) in custom_paths:
                    continue
                if absolute:
                    directories.append({'name': item.name, 'path': str(resolved)})
                else:
                    directories.append({'name': item.name, 'path': str(item.relative_to(root))})
            elif item.is_file() and item.suffix.lower() in AUDIO_EXTENSIONS:
                if absolute:
                    files.append({'name': item.name, 'path': str(resolved), 'relative_path': str(resolved)})
                else:
                    relative = str(item.relative_to(root))
                    files.append({'name': item.name, 'path': str(item), 'relative_path': relative})
        if not path:
            directories.extend(custom_roots)
        directories.sort(key=lambda entry: entry['name'].casefold())
        files.sort(key=lambda entry: entry['name'].casefold())
        return {'directories': directories, 'files': files, 'current_path': path}
    except (OSError, ValueError) as error:
        return {'error': str(error), 'directories': [], 'files': [], 'current_path': path}


WEB_PAGE = '''<!doctype html>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>0hex01 Remote</title>
<style>
body{background:#101418;color:#e8eef4;font-family:sans-serif;margin:0;padding:10px}
button{background:#2196F3;color:#fff;border:0;border-radius:4px;padding:8px 10px;margin:2px}
button:active{background:#0D47A1}
button.on{background:#0D47A1}
button:disabled{opacity:.4}
.queue{max-height:30vh;overflow:auto;margin:6px 0;padding-left:24px;font-size:12px;border:1px solid #333;border-radius:4px}
.queue li{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding:4px 6px;cursor:pointer;user-select:none;-webkit-user-select:none}
.queue li.now{color:#7fd0ff;font-weight:bold}
.queue li.now::before{content:'\25B8 '}
.queue li.sel{background:#1d3d6e}
.row{display:flex;align-items:center;gap:8px;padding:6px 4px;border-bottom:1px solid #223}
.row label{flex:1}
.row input{width:22px;height:22px}
#stat{padding:8px;background:#1c2630;border-radius:4px;margin-bottom:8px}
#crumb{color:#9fc6ff;font-size:13px;padding:4px}
.sel{font-size:13px;color:#9fc6ff;padding:4px}
.err{color:#ff8a80;padding:4px}
</style>
<div id="stat">connecting&hellip;</div>
<div>
<button onclick="act('play')">Play</button>
<button onclick="act('pause')">Pause</button>
<button onclick="act('stop')">Stop</button>
<button onclick="act('previous')">&#9198; Last</button>
<button onclick="act('next')">&#9197; Next</button>
<button onclick="act('queue')">Play playlist</button>
<button id="ordBtn" onclick="act('order')">In order</button>
<button id="rndBtn" onclick="act('random')">Random</button>
<button onclick="act('clear')">Clear</button>
</div>
<ol id="queue" class="queue"></ol>
<div class="sel" id="selc">0 selected</div>
<button id="playSel" onclick="playSelected()" disabled>Play selected</button>
<div>
<button onclick="home()">Root</button>
<button onclick="back()">Back</button>
<span id="crumb">/</span>
</div>
<div class="err" id="err"></div>
<div id="list"></div>
<script>
const T='__TOKEN__';
const stat=document.getElementById('stat'),selc=document.getElementById('selc'),
list=document.getElementById('list'),crumb=document.getElementById('crumb'),
err=document.getElementById('err'),playBtn=document.getElementById('playSel'),
ordBtn=document.getElementById('ordBtn'),rndBtn=document.getElementById('rndBtn'),
queue=document.getElementById('queue');
const sel={},enc=p=>p.split('/').map(encodeURIComponent).join('/');
let path='',selTrack=-1;
async function api(u,o){const r=await fetch(u,Object.assign({headers:{'Authorization':'Bearer '+T,'Content-Type':'application/json'}},o||{}));return r.json()}
function modeButtons(random){rndBtn.className=random?'on':'';ordBtn.className=random?'':'on'}
function renderStatus(s){if(s.error){stat.textContent='Playlist: '+s.error;return}
stat.textContent=s.count+' tracks · '+s.playback+' · '+(s.random?'random':'in order');
modeButtons(s.random);queue.innerHTML='';
if(selTrack>=(s.tracks||[]).length)selTrack=-1;
(s.tracks||[]).forEach((t,i)=>{const li=document.createElement('li');
li.textContent=t;li.className=(i===s.current?'now ':'')+(i===selTrack?'sel':'');
// click only: webview already suppresses clicks on scroll gestures
li.onclick=()=>{selTrack=(selTrack===i?-1:i);renderStatus(s)};
queue.append(li)})}
async function refresh(){try{renderStatus(await api('/api/playlist'))}catch(e){stat.textContent='playlist unavailable'}}
async function load(){err.textContent='';try{const d=await api('/api/music'+(path?'/'+enc(path):''));
list.innerHTML='';crumb.textContent=path.startsWith('/')?path:'/'+(path||'');
if(d.error)err.textContent=d.error;
(d.directories||[]).forEach(x=>row('📁 '+x.name,'directory',x.path,true));
(d.files||[]).forEach(x=>row('🎵 '+x.name,'file',x.relative_path,false))}catch(e){err.textContent='could not load folder'}}
function row(label,type,p,isDir){const r=document.createElement('div');r.className='row';
const c=document.createElement('input');c.type='checkbox';c.checked=!!sel[type+':'+p];
c.onchange=()=>{if(c.checked)sel[type+':'+p]={type:type,path:p};else delete sel[type+':'+p];upd()};
const s=document.createElement('label');s.textContent=label;
const a=document.createElement('button');a.textContent='+';a.title='add to playlist';
a.onclick=e=>{e.stopPropagation();addSel(type,p)};
r.append(c,s,a);
if(isDir){const b=document.createElement('button');b.textContent='Open';
b.onclick=()=>{path=p;load()};s.onclick=b.onclick;r.append(b)}
else{s.onclick=()=>{c.checked=!c.checked;c.onchange()}}
list.append(r)}
async function addSel(type,p){const body={action:'add',selections:[{type:type,path:p}]};
if(selTrack>=0){body.after=selTrack;selTrack=-1}
const s=await api('/api/playlist',{method:'POST',body:JSON.stringify(body)});
if(s.error)err.textContent=s.error;renderStatus(s)}
function upd(){const n=Object.keys(sel).length;selc.textContent=n+' selected';playBtn.disabled=!n}
function back(){if(!path)return;path=path.split('/').slice(0,-1).join('/');load()}
function home(){path='';load()}
async function act(a){let extra={};
if(a==='play'&&selTrack>=0){a='playat';extra={index:selTrack};selTrack=-1}
if(a==='random'||a==='order')modeButtons(a==='random');
if(a==='next'||a==='previous'){const n=queue.children.length;
if(n){const cur=[...queue.children].findIndex(l=>l.className==='now');
[...queue.children].forEach(l=>l.className='');
queue.children[((cur+(a==='next'?1:-1))%n+n)%n].className='now'}}
const s=await api('/api/playlist',{method:'POST',body:JSON.stringify(Object.assign({action:a},extra))});
if(s.error)err.textContent=s.error;renderStatus(s)}
async function playSelected(){playBtn.disabled=true;const s=await api('/api/playlist',
{method:'POST',body:JSON.stringify({action:'replace',selections:Object.values(sel)})});
if(s.error){err.textContent=s.error;upd()}else{Object.keys(sel).forEach(k=>delete sel[k]);upd()}renderStatus(s)}
load();refresh();setInterval(refresh,8000);
</script>'''


class APIHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # suppress log spam

    def send_json(self, data, status=200):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def check_auth(self):
        auth = self.headers.get('Authorization', '')
        if not auth.startswith('Bearer '):
            return False
        token = auth[7:]
        return token == get_token()

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type')
        self.end_headers()

    def do_GET(self):
        if self.path == '/api/status':
            if not self.check_auth():
                self.send_json({'error': 'unauthorized'}, 401)
                return
            self.send_json(get_status())
        elif self.path in ('/api/web', '/api/web/'):
            if not self.check_auth():
                self.send_json({'error': 'unauthorized'}, 401)
                return
            body = WEB_PAGE.replace('__TOKEN__', get_token() or '').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
        elif self.path == '/api/playlist':
            if not self.check_auth():
                self.send_json({'error': 'unauthorized'}, 401)
                return
            try:
                result = VlcPlayer().status()
                logging.getLogger('remote-radio-api').info(
                    'playlist status succeeded tracks=%d', result['count'])
                self.send_json(result)
            except (GLib.Error, RuntimeError, OSError, ValueError) as error:
                logging.getLogger('remote-radio-api').exception(
                    'playlist status failed error=%s', type(error).__name__)
                self.send_json({'error': 'Playlist status unavailable'}, 503)
        elif self.path.startswith('/api/music'):
            if not self.check_auth():
                self.send_json({'error': 'unauthorized'}, 401)
                return
            # Extract path parameter and URL decode it
            path = ''
            if len(self.path) > len('/api/music'):
                path = self.path[len('/api/music'):]
                if path.startswith('/'):
                    path = path[1:]
                path = unquote(path)
            self.send_json(list_music(path))
        else:
            self.send_json({'error': 'not found'}, 404)

    def do_POST(self):
        if not self.check_auth():
            self.send_json({'error': 'unauthorized'}, 401)
            return

        if self.path.startswith('/api/phoneaudio'):
            self.handle_phone_audio()

        elif self.path == '/api/command':
            try:
                content_len = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(content_len)
                data = json.loads(body.decode())
                cmd = data.get('command')
                if cmd not in commands:
                    self.send_json({'error': 'unknown command'}, 400)
                    return
                target = commands[cmd]
                # Optional argument, validated so it can't become a second
                # command - currently only stream-monitor takes one.
                arg = data.get('arg')
                if arg is not None:
                    if cmd not in ('stream-monitor', 'stream-headset') \
                            or not isinstance(arg, str) \
                            or not re.fullmatch(r'[A-Za-z0-9_.-]+', arg):
                        self.send_json({'error': 'invalid arg'}, 400)
                        return
                    target += ' ' + arg
                # Detach: run command, don't block API
                subprocess.Popen(target, shell=True,
                                 stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                self.send_json({'status': 'sent', 'command': cmd})
            except Exception as e:
                self.send_json({'error': str(e)}, 500)

        elif self.path == '/api/playlist':
            try:
                length = int(self.headers.get('Content-Length', 0))
                if length < 1 or length > 65536:
                    raise ValueError('Invalid request size')
                data = json.loads(self.rfile.read(length))
                action = data.get('action')
                if action not in ('replace', 'clear', 'play', 'pause', 'stop', 'order', 'random',
                                  'next', 'previous', 'add', 'queue', 'playat', 'delete', 'move', 'onair'):
                    raise ValueError('Unknown playlist action')
                files = selected_music(data.get('selections')) if action in ('replace', 'add') else None
                with PLAYLIST_LOCK:
                    player = ensure_streaming_player(force_on_air=(action == 'onair')) if action in ('replace', 'add', 'play', 'onair') else VlcPlayer()
                    if action == 'replace':
                        result = player.replace(files)
                    elif action == 'add':
                        result = player.add(files, data.get('after'))
                    elif action == 'clear':
                        result = player.clear()
                    elif action == 'playat':
                        result = player.play_at(data.get('index'))
                    elif action == 'delete':
                        result = player.delete(data.get('index'))
                    elif action == 'move':
                        result = player.move(data.get('from'), data.get('to'))
                    elif action == 'onair':
                        result = player.control('play')
                    else:
                        result = player.control(action)
                logging.getLogger('remote-radio-api').info(
                    'playlist action=%s succeeded tracks=%d selected=%d',
                    action, result['count'], len(files) if files else 0)
                self.send_json(result)
            except (ValueError, UnicodeError, json.JSONDecodeError) as error:
                logging.getLogger('remote-radio-api').warning(
                    'playlist request rejected error=%s', type(error).__name__)
                self.send_json({'error': str(error)}, 400)
            except (GLib.Error, RuntimeError, OSError, IndexError) as error:
                logging.getLogger('remote-radio-api').exception(
                    'playlist action failed error=%s', type(error).__name__)
                message = str(error) if isinstance(error, RuntimeError) else 'VLC playlist operation failed'
                self.send_json({'error': message}, 503)

        else:
            self.send_json({'error': 'not found'}, 404)

    def read_body_chunks(self):
        te = self.headers.get('Transfer-Encoding', '').lower()
        if te == 'chunked':
            while True:
                line = self.rfile.readline().strip()
                size = int(line.split(b';')[0], 16)
                if size == 0:
                    while self.rfile.readline().strip() not in (b'',):
                        pass
                    return
                data = self.rfile.read(size)
                yield data
                self.rfile.read(2)
        else:
            n = int(self.headers.get('Content-Length', 0))
            while n > 0:
                data = self.rfile.read(min(n, 65536))
                if not data:
                    return
                n -= len(data)
                yield data

    # NOTE - routing, not muting: phone audio plays as a pacat sink-input
    # on the broadcast sink, so it reaches listeners but NOT the laptop
    # speakers (same pattern as stream-micon - avoids mic feedback).
    # Audio arrives as short segments (or one long stream); either way the
    # bytes are spliced into a shared pacat so latency stays bounded.
    def handle_phone_audio(self):
        try:
            for chunk in self.read_body_chunks():
                phone_audio_write(chunk)
            self.send_json({'status': 'ok'})
        except (BrokenPipeError, ConnectionError, ValueError, OSError) as error:
            logging.getLogger('remote-radio-api').warning(
                'phone audio failed error=%s', type(error).__name__)


PHONE_PACAT = ['pacat', '--playback', '--format=s16le', '--rate=44100',
               '--channels=1', '--latency-msec=250', '-d', 'broadcast',
               '--client-name=remote-phone-audio']


def phone_audio_write(data):
    with PHONE_AUDIO_LOCK:
        proc = PHONE_AUDIO['proc']
        if proc is None or proc.poll() is not None:
            proc = subprocess.Popen(
                PHONE_PACAT, stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            PHONE_AUDIO['proc'] = proc
            normalize_phone_volume()
        proc.stdin.write(data)
        proc.stdin.flush()
        PHONE_AUDIO['last'] = time.monotonic()


def normalize_phone_volume():
    # stream-restore may remember a boosted volume for new sink-inputs;
    # pin the phone-audio input at 100% so it doesn't clip into a blast
    for _ in range(30):
        try:
            out = subprocess.run(['pactl', 'list', 'sink-inputs'],
                capture_output=True, text=True, timeout=3).stdout
            for block in out.split('Sink Input #')[1:]:
                if 'remote-phone-audio' in block:
                    idx = block.split('\n', 1)[0].strip()
                    subprocess.run(['pactl', 'set-sink-input-volume', idx, '100%'],
                        capture_output=True, timeout=3)
                    return
        except (OSError, subprocess.SubprocessError):
            return
        time.sleep(0.1)


def phone_audio_reaper():
    while True:
        time.sleep(2)
        with PHONE_AUDIO_LOCK:
            proc = PHONE_AUDIO['proc']
            if proc is not None and (time.monotonic() - PHONE_AUDIO['last'] > 5
                    or proc.poll() is not None):
                try:
                    proc.stdin.close()
                except Exception:
                    pass
                proc.terminate()
                PHONE_AUDIO['proc'] = None


def daemonize():
    if os.fork(): os._exit(0)
    os.setsid()
    if os.fork(): os._exit(0)
    os.chdir('/')
    os.umask(0o077)
    sys.stdin.close()
    sys.stdout.close()
    sys.stderr.close()

def main():
    # Check for existing instance
    try:
        if os.path.exists(PID_FILE):
            old_pid = int(open(PID_FILE).read().strip())
            try:
                os.kill(old_pid, 0)
                print(f"API server already running (PID {old_pid})")
                sys.exit(1)
            except OSError:
                pass  # stale PID file
    except (OSError, ValueError):
        pass

    # Ensure token exists
    if not get_token():
        tok = generate_token()
        set_token(tok)
        print(f"Generated auth token: {tok}")
        print("Use this token in the Android app.")

    if not os.environ.get('REMOTE_RADIO_NO_DAEMON'):
        daemonize()
    configure_logging()
    with open(PID_FILE, 'w') as f:
        f.write(str(os.getpid()))

    signal.signal(signal.SIGTERM, lambda sig, frame: (os.remove(PID_FILE), os._exit(0)))
    signal.signal(signal.SIGINT, lambda sig, frame: (os.remove(PID_FILE), os._exit(0)))

    threading.Thread(target=phone_audio_reaper, daemon=True).start()
    server = ThreadingHTTPServer(('0.0.0.0', PORT), APIHandler)
    server.serve_forever()

if __name__ == '__main__':
    main()
