// Required production embed contract. No network, credentials, or services.
const fs = require('node:fs');
const path = require('node:path');
async function checkProductionEmbed(widgetSource, middlewareSource) {
  function assert(ok, message) { if (!ok) throw new Error(message); }
  const publicPaths = middlewareSource.match(/const PUBLIC_PATHS = \[([^\]]+)\]/);
  assert(publicPaths && /['"]\/embed\/['"]/.test(publicPaths[1]), 'Public widget path missing');
  assert(middlewareSource.includes('pathname.startsWith(p)') &&
    middlewareSource.includes('if (!token)') && middlewareSource.includes("new URL('/auth/login'") &&
    middlewareSource.includes('withBrandCookie(request, await guard(request))'), 'Auth or branding guard changed');
  function rig() {
    const requests = [], sockets = [], peers = [], tracks = [], statuses = [];
    const window = { location: { hostname: 'example.test', origin: 'https://example.test' } };
    const document = { readyState: 'loading', addEventListener() {} };
    const quiet = { log() {}, error() {}, warn() {} };
    const navigator = { mediaDevices: { async getUserMedia() {
      const track = { stopped: false, stop() { this.stopped = true; } }; tracks.push(track);
      return { getTracks: () => [track] };
    } } };
    class WebSocket {
      static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
      constructor(url) { this.url = url; this.readyState = 0; this.sent = []; sockets.push(this);
        Promise.resolve().then(() => { this.readyState = 1; this.onopen(); });
      }
      send(s) { this.sent.push(JSON.parse(s)); }
      close() { this.readyState = 3; }
    }
    class Peer {
      constructor() { this.connectionState = 'new'; this.iceConnectionState = 'new'; this.signalingState = 'stable'; peers.push(this); }
      addTrack() {}
      async createOffer() { return { sdp: 'mock-sdp' }; }
      async setLocalDescription() {}
      close() { this.signalingState = 'closed'; }
    }
    async function fetch(url, opts) {
      requests.push({ url, opts });
      if (url.endsWith('/init')) return { ok: true, json: async () => ({ session_token: 'ordinary-session', workflow_run_id: 51, config: { workflow_id: 42 } }) };
      if (url.includes('/turn-credentials/')) return { ok: true, json: async () => ({ uris: ['turn:example.test'], username: 'u', password: 'p' }) };
      throw new Error('Unexpected fetch');
    }
    new Function('window','document','navigator','WebSocket','RTCPeerConnection','fetch','crypto','console', widgetSource)(
      window, document, navigator, WebSocket, Peer, fetch, { getRandomValues(a) { a.fill(1); } }, quiet);
    const api = window.DograhWidget;
    const state = api.getState();
    state.config = { token: 'embed-token', workflowId: 42, embedMode: 'headless', apiBaseUrl: 'https://voice.example.test', contextVariables: {} };
    state.audioElement = { srcObject: {} };
    api.onStatusChange(s => statuses.push(s));
    return { api, state, requests, sockets, peers, tracks, statuses };
  }
  const a = rig();
  await a.api.start({ sessionToken: 'server-issued', workflowRunId: 77 });
  assert(a.requests.length === 1 && a.requests[0].url.endsWith('/turn-credentials/server-issued'), 'Server session must skip anonymous init');
  assert(a.sockets[0].url.endsWith('/signaling/server-issued'), 'Wrong signaling session');
  assert(a.sockets[0].sent[0].payload.workflow_run_id === 77, 'Wrong workflow run');
  a.peers[0].connectionState = 'connected';
  a.peers[0].onconnectionstatechange();
  assert(a.state.connectionStatus === 'connected', 'Connection did not reach connected');
  await a.sockets[0].onmessage({ data: JSON.stringify({ type: 'error', payload: { error_type: 'pipeline_failed', message: 'Server error' } }) });
  assert(a.state.connectionStatus === 'failed' && !a.state.pc && !a.state.ws && !a.state.stream &&
    a.tracks[0].stopped && a.peers[0].signalingState === 'closed' && a.sockets[0].readyState === 3 &&
    a.state.audioElement.srcObject === null, 'Pipeline error failed to release call resources');
  a.peers[0].onconnectionstatechange();
  assert(a.state.connectionStatus === 'failed', 'Late ICE event resurrected failed call');
  await a.api.start({ sessionToken: 'new-server-session', workflowRunId: 78 });
  a.sockets[0].onclose({ reason: 'call ended' });
  await a.sockets[0].onmessage({ data: JSON.stringify({ type: 'call-ended' }) });
  a.peers[0].onconnectionstatechange();
  assert(a.state.ws === a.sockets[1] && a.state.pc === a.peers[1] && a.state.connectionStatus === 'connecting', 'Old connection interfered with new session');
  a.sockets[1].onclose({ reason: 'pipeline failed' });
  assert(a.state.connectionStatus === 'failed' && a.tracks[1].stopped && !a.state.pc, 'Unexpected signaling close leaked call resources');
  const ordinary = rig();
  await ordinary.api.start({ type: 'click' });
  assert(ordinary.requests[0].url.endsWith('/init') && ordinary.requests[1].url.endsWith('/turn-credentials/ordinary-session') &&
    ordinary.sockets[0].sent[0].payload.workflow_run_id === 51, 'Ordinary embed flow regressed');
  await ordinary.sockets[0].onmessage({ data: JSON.stringify({ type: 'error' }) });
  assert(ordinary.state.connectionStatus === 'failed' && ordinary.tracks[0].stopped, 'Missing error payload did not terminate call');
  return 'PASS: public-path/auth/brand source contract; server session; normal session; failure cleanup; stale transport isolation; signaling close; missing error payload';
}
const root = path.resolve(__dirname, '..');
checkProductionEmbed(fs.readFileSync(path.join(root, 'public/embed/dograh-widget.js'), 'utf8'), fs.readFileSync(path.join(root, 'src/middleware.ts'), 'utf8')).then(console.log).catch(error => { console.error(error); process.exitCode = 1; });
