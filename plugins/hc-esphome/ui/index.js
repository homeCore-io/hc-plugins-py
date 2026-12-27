// hc-esphome's screens, plain JS with no build step. Two elements, one for
// each tab of the plugin's page:
//
// - hc-esphome-page (slot plugin.page, Overview): the figures, what needs a
//   look, the Device Builder and finding boards on the network.
// - hc-esphome-devices (slot plugin.devices, Devices): every device the plugin
//   has, drawn a row per board (how it is doing, its firmware, changing or
//   removing it) with the devices it provides listed under it, and adding a
//   board. Found, narrowed and sorted with the app's list tools
//   (<hc-list-tools>), which count and search the devices, boards and the
//   ones they provide alike.
//
// Both are one class told which to draw: they read the same answer from the
// plugin and share the form that adds a board.
//
// A board's key goes to the plugin and never comes back: the page only knows
// whether a board has one.

const DOCS = 'https://homecore.io/docs/plugins/esphome';

const CSS = `
:host { display: block; color: var(--ink); }
.page { display: flex; flex-direction: column; gap: var(--space-4, 16px); }
.hc-panel-body { display: flex; flex-direction: column; gap: var(--space-3, 12px); }
.row { display: flex; flex-wrap: wrap; gap: var(--space-2, 8px); align-items: center; }
.row .hc-input { flex: 1 1 180px; min-width: 0; }
.err { color: var(--state-bad, var(--alert)); font-size: var(--text-note); margin: 0; }
form { display: grid; gap: var(--space-3, 12px); max-width: min(100%, 520px); }
.two { display: grid; grid-template-columns: minmax(0, 1fr) 110px; gap: var(--space-3, 12px); }
.name { display: flex; flex-direction: column; gap: 2px; flex: 1; min-width: 0; }
.name b { font-weight: 600; }
.link { padding: 0; border: 0; background: none; color: inherit; font: inherit; font-weight: 600; text-align: left; overflow-wrap: anywhere; cursor: pointer; }
.link:hover { text-decoration: underline; }
.hc-notice-text .hc-small { display: block; }
tr.kids > td { padding-block-start: 0; }
tr.kids .kids-head { display: block; }
.acts-top { display: contents; }
#top:empty, #form:empty, #found:empty, #boards:empty { display: none; }
.count { display: inline-flex; align-items: center; gap: var(--space-2, 8px); white-space: nowrap; }
.acts { justify-content: flex-end; }
@media (max-width: 640px) { table.hc-data.hc-table tbody tr { padding-inline: var(--space-4); } .acts { justify-content: flex-start; flex-wrap: wrap; } }
.sw { display: flex; align-items: center; gap: var(--space-3, 12px); cursor: pointer; }
.sw > span { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.sw b { font-size: var(--text-body); font-weight: 600; }
a { color: var(--accent); }
#wall:empty { display: none; }
.wall { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 300px), 1fr)); gap: var(--space-3, 12px); }
.bd { display: flex; flex-direction: column; gap: var(--space-2, 8px); min-width: 0; padding: var(--space-3, 12px); border: 1px solid var(--line); border-radius: var(--r-l); background: var(--surface-2); }
.bd.bad { border-color: var(--state-bad); }
.bd-top { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: var(--space-3, 12px); min-width: 0; cursor: pointer; border-radius: var(--r-m); }
.bd-top:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.bd-top:hover b { text-decoration: underline; }
.bd-words { display: flex; flex-direction: column; gap: 2px; min-width: 0; align-items: flex-start; }
.bd-words b { font-weight: 600; overflow-wrap: anywhere; }
.pcb { flex: none; fill: none; stroke: var(--line-strong); stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
.pcb .card { fill: var(--surface); }
.pcb .can { fill: var(--track-off); stroke: var(--ink-muted); }
.pcb .trace { stroke: var(--ink-muted); }
.pcb .pin { fill: var(--ink-muted); stroke: none; opacity: 0.6; }
.pcb .led { stroke: none; fill: var(--ink-muted); }
.bd.good .pcb .led { fill: var(--state-good); }
.bd.info .pcb .led { fill: var(--accent); }
.bd.bad .pcb .led { fill: var(--state-bad); }
.bd.good .pcb .wave { stroke: var(--state-good); }
.pcb .wave { stroke: none; }
.bd.off .pcb, .bd.bad .pcb { opacity: 0.6; }
.kids { display: flex; flex-wrap: wrap; gap: var(--space-2, 8px); }
.kid { all: unset; box-sizing: border-box; cursor: pointer; display: inline-flex; align-items: baseline; gap: var(--space-2, 8px); max-width: 100%; padding: 3px var(--space-2, 8px); border: 1px solid var(--line); border-radius: var(--r-pill); background: var(--surface); font-size: var(--text-small); }
.kid:hover { border-color: var(--line-strong); }
.kid:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.kid span { color: var(--ink-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kid b { font-weight: 600; font-variant-numeric: tabular-nums; white-space: nowrap; }
.kid.on { border-color: var(--state-on); }
.kid.on b { color: var(--state-on); }
.kid.bad b { color: var(--state-bad); }
`;

/** A board, drawn: its radio's can and antenna, its pins, its USB port, and a light that says how the link is. */
const PCB = `<svg class="pcb" viewBox="0 0 96 60" width="96" height="60" aria-hidden="true">
	<rect class="card" x="6" y="8" width="84" height="44" rx="5"/>
	<rect class="can" x="14" y="17" width="30" height="26" rx="2"/>
	<path class="trace" d="M48 20h6v6h6v-6h6v6h6v-6h6"/>
	<rect x="78" y="33" width="12" height="12" rx="1.5"/>
	<circle class="led" cx="56" cy="38" r="3.2"/>
	<path class="wave" d="M62 33a7 7 0 0 1 0 10M66 30a12 12 0 0 1 0 16"/>
	${[14, 22, 30, 38, 46, 54, 62, 70].map((x) => `<circle class="pin" cx="${x}" cy="12" r="1.3"/><circle class="pin" cx="${x}" cy="48" r="1.3"/>`).join('')}
</svg>`;
/** The most of a board's devices Overview shows as chips; the rest are counted. */
const KIDS_SHOWN = 8;

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const TAG = { connected: ['good', 'Connected'], connecting: ['info', 'Connecting'], offline: ['off', 'Offline'], error: ['bad', 'Not connecting'] };

// ── The Devices tab's list: what its search, chips and sorts look at ─────

const CHIPS = [
	{ id: 'boards', label: 'Boards' },
	// A chip per kind of device the boards provide goes here (kindChips).
	{ id: 'update', label: 'Firmware to install' },
	{ id: 'offline', label: 'Not connected', bad: true },
	{ id: 'failed', label: 'Install failed', bad: true }
];
const SORTS = [
	{ id: 'trouble', label: 'Trouble first' },
	{ id: 'name', label: 'Name' },
	{ id: 'room', label: 'Room' },
	{ id: 'heard', label: 'Last heard' },
	{ id: 'address', label: 'Address' },
	{ id: 'count', label: 'Most devices' }
];
const boardName = (b) => b.name || b.board_name || b.host || '';
const fwWaiting = (b) => b.firmware?.status === 'available' || b.firmware?.status === 'changed';
/** Trouble first: not connecting, offline, connecting, a failed install or a refused action, firmware waiting, the rest. */
function boardRank(b) {
	if (b.status === 'error') return 0;
	if (b.status === 'offline') return 1;
	if (b.status !== 'connected') return 2;
	if (b.firmware?.status === 'failed' || b.refused) return 3;
	return fwWaiting(b) ? 4 : 5;
}
/** A board not connected, or a device not answering. */
const rowOffline = (r) => (r.b && !r.kid ? r.b.status !== 'connected' : r.d?.available === false || (!!r.b && r.b.status !== 'connected'));
/** An address as something to sort by: 10.0.0.9 before 10.0.0.40. */
const addressKey = (b) => String(b.host ?? '').replace(/\d+/g, (n) => n.padStart(3, '0'));

const KINDS = { light: 'Light', switch: 'Switch', sensor: 'Sensor', binary_sensor: 'Sensor', contact_sensor: 'Contact sensor', thermostat: 'Thermostat', cover: 'Cover', fan: 'Fan', lock: 'Lock', valve: 'Valve', button: 'Button', media_player: 'Media player', siren: 'Siren' };
/** A device's kind in words. */
function kindWords(d) {
	const t = String(d.device_type ?? '');
	if (KINDS[t]) return KINDS[t];
	const w = t.replace(/_/g, ' ').trim();
	return w ? w.charAt(0).toUpperCase() + w.slice(1) : 'Device';
}
const KINDS_MANY = { light: 'Lights', switch: 'Switches', sensor: 'Sensors', binary_sensor: 'Sensors', contact_sensor: 'Contact sensors', thermostat: 'Thermostats', cover: 'Covers', fan: 'Fans', lock: 'Locks', valve: 'Valves', button: 'Buttons', media_player: 'Media players', siren: 'Sirens' };
/** The chip a kind of device has: `binary_sensor` shares the sensors'. */
const kindChip = (d) => `kind-${String(d.device_type || 'device') === 'binary_sensor' ? 'sensor' : String(d.device_type || 'device')}`;
/** The chips for the kinds of device the boards provide, by name. */
function kindChips(devices) {
	const seen = new Map();
	for (const d of devices) if (!seen.has(kindChip(d))) seen.set(kindChip(d), KINDS_MANY[d.device_type] ?? (d.device_type ? `${kindWords(d)}s` : 'Other devices'));
	return [...seen].map(([id, label]) => ({ id, label })).sort((a, b) => a.label.localeCompare(b.label));
}
const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : undefined);
/** What a device says now: a tone for the dot ('' = plain words) and the words. */
function nowWords(host, d) {
	if (d.available === false) return ['bad', 'Not answering'];
	const a = d.attributes ?? {};
	const temp = (c) => host?.units?.show?.(c, '°C')?.text ?? `${Math.round(c * 10) / 10} °C`;
	if (typeof a.locked === 'boolean') return a.locked ? ['good', 'Locked'] : ['on', 'Unlocked'];
	if (typeof a.hvac_mode === 'string') {
		const mode = a.hvac_mode.replace(/_/g, ' ');
		const t = num(a.temperature);
		return [a.hvac_mode === 'off' ? 'off' : 'on', [mode.charAt(0).toUpperCase() + mode.slice(1), t !== undefined ? temp(t) : ''].filter(Boolean).join(' · ')];
	}
	const pos = num(a.position);
	if (pos !== undefined) {
		const moving = a.moving === 'opening' ? 'Opening' : a.moving === 'closing' ? 'Closing' : '';
		const where = pos <= 0 ? 'Closed' : pos >= 100 ? 'Open' : `${Math.round(pos)}% open`;
		return [pos <= 0 ? 'off' : 'on', moving ? `${moving} · ${where}` : where];
	}
	if (typeof a.open === 'boolean') return a.open ? ['on', 'Open'] : ['off', 'Closed'];
	if (typeof a.on === 'boolean') {
		const level = num(a.brightness_pct) ?? num(a.speed_pct);
		return a.on ? ['on', level !== undefined ? `On · ${Math.round(level)}%` : 'On'] : ['off', 'Off'];
	}
	const t = num(a.temperature);
	if (t !== undefined) {
		const h = num(a.humidity);
		return ['', [temp(t), h !== undefined ? `${Math.round(h)}%` : ''].filter(Boolean).join(' · ')];
	}
	const said = Object.entries(a).filter(([, v]) => v !== null && v !== undefined && typeof v !== 'object');
	if (said.length === 1) return ['', `${said[0][0].replace(/_/g, ' ')}: ${said[0][1]}`];
	return ['', said.length ? `${said.length} readings` : 'Nothing reported yet'];
}
/** "5 min ago", for when something was last heard. */
function ago(iso, now = Date.now()) {
	const at = Date.parse(iso ?? '');
	if (!Number.isFinite(at)) return '';
	const s = Math.max(0, (now - at) / 1000);
	if (s < 60) return 'just now';
	if (s < 3600) return `${Math.round(s / 60)} min ago`;
	if (s < 86400) return `${Math.round(s / 3600)} h ago`;
	return `${Math.round(s / 86400)} d ago`;
}
/** Where the plugin's own Devices tab is, narrowed to a chip when one is given. */
const devicesHref = (host, chip) =>
	`/settings/plugins/${encodeURIComponent(host.pluginId)}?tab=devices${chip ? `&show=${encodeURIComponent(chip)}` : ''}`;

class EspHomeScreen extends HTMLElement {
	#kind; // 'overview' or 'devices'
	#host;
	#loaded = false;
	#devices = []; // homeCore's devices of this plugin, live
	#devicesKey = '';
	#wallHtml = '';
	#chipsKey = ''; // the kinds of device the chips were last made for
	#tools;
	#older = false; // an app without the Devices tab's own screen: the boards are drawn under Overview
	#boards = [];
	#discovery = false;
	#error = '';
	#form = null; // { id?, name, host, port, key } while adding or changing
	#busy = '';
	#said = '';
	#bad = false;
	#found = null;
	#builderUrl = '';
	#builderBoards = null;
	#builderErr = '';
	#builderUser = '';
	#builderSignIn = false;
	#builderOpen = false;
	#builderHere = '';
	#installing = {}; // board id → what its install is doing, while this page runs one
	#timer;
	#unsub;

	constructor(kind) {
		super();
		this.#kind = kind;
		this.attachShadow({ mode: 'open' });
	}

	set host(h) {
		if (this.#host === h) return;
		this.#host = h;
		const own = new CSSStyleSheet();
		own.replaceSync(CSS);
		this.shadowRoot.adoptedStyleSheets = h?.theme?.sheet ? [h.theme.sheet, own] : [own];
		this.shadowRoot.addEventListener('click', (e) => this.#click(e));
		this.shadowRoot.addEventListener('change', (e) => {
			// The list tools' own: what to show changed.
			if (this.#tools && e.target === this.#tools) return this.#drawBoards();
			if (e.target?.dataset?.do === 'discovery') this.#setDiscovery(e.target.checked);
		});
		this.shadowRoot.addEventListener('submit', (e) => {
			e.preventDefault();
			this.#save();
		});
		this.#skeleton();
		this.#follow();
		this.#load();
	}
	get host() {
		return this.#host;
	}

	connectedCallback() {
		clearInterval(this.#timer);
		// Not while something is being typed: the redraw would wipe it.
		this.#timer = setInterval(() => !this.#form && !this.#typing() && this.#load(), 8000);
		// Put back on the page after being taken off: follow the devices again.
		if (this.#host && !this.#unsub) this.#follow();
	}

	/** What stays while the rest is drawn again: the list tools keep the search box and its focus. */
	#skeleton() {
		if (this.#kind === 'devices') {
			this.shadowRoot.innerHTML = `<div class="page">
	<div id="top" class="page"></div>
	<hc-list-tools placeholder="Find a board or device"><span class="acts-top" id="acts"></span></hc-list-tools>
	<div id="form"></div>
	<div id="found"></div>
	<div id="boards"></div>
</div>`;
			this.#tools = this.shadowRoot.querySelector('hc-list-tools');
			this.#tools.chips = CHIPS;
			this.#tools.sorts = SORTS;
		} else {
			this.shadowRoot.innerHTML = '<div class="page"><div id="wall"></div><div id="main" class="page"></div><div id="older"></div></div>';
			// An app from before the Devices tab took a plugin's own screen: the
			// boards, and adding one, would be nowhere, so they stay here.
			// TRANSITION(plugin-devices-tab): remove with the app-before-0.1.125 fallback.
			this.#older = !customElements.get('hc-list-tools');
			if (this.#older) {
				const devices = document.createElement('hc-esphome-devices');
				devices.host = this.#host;
				this.shadowRoot.getElementById('older').append(devices);
			}
		}
		this.#draw();
	}

	/**
	 * homeCore's devices, for what each board provides. Drawn again only when
	 * what the list shows of them changed, and never the form with it.
	 */
	#follow() {
		this.#unsub?.();
		this.#unsub = undefined;
		this.#unsub = this.#host.devices?.subscribe?.((list) => {
			// This plugin's own (a host that does not say whose a device is gives only these).
			this.#devices = (list ?? []).filter((d) => !d.plugin_id || d.plugin_id === this.#host.pluginId);
			const key = JSON.stringify(
				this.#devices.map((d) => [d.device_id, this.#host.devices.label(d), d.room ?? null, d.device_type ?? null, d.last_seen ? ago(d.last_seen) : null, nowWords(this.#host, d)])
			);
			if (key === this.#devicesKey) return;
			this.#devicesKey = key;
			if (this.#kind === 'devices') this.#drawBoards();
			else this.#drawWall();
		});
	}

	#typing() {
		return this.shadowRoot.activeElement?.matches?.('input') ?? false;
	}
	disconnectedCallback() {
		clearInterval(this.#timer);
		this.#unsub?.();
		this.#unsub = undefined;
	}

	get #admin() {
		return !!this.#host?.me?.isAdmin;
	}

	async #load() {
		if (!this.#host) return;
		const r = await this.#host.query('boards');
		this.#loaded = true;
		if (!r.ok || r.data?.status === 'error') this.#error = (r.ok ? r.data.error : r.error) || 'The plugin did not answer.';
		else {
			this.#error = '';
			this.#boards = r.data.boards ?? [];
			this.#discovery = !!r.data.discovery;
			const url = r.data.builder_url || '';
			if (url !== this.#builderUrl) this.#builderBoards = null;
			this.#builderUrl = url;
			this.#builderUser = r.data.builder_username || '';
			this.#builderOpen = !!r.data.builder_open;
			this.#builderHere = r.data.builder_here || '';
		}
		// The Device Builder's boards are Overview's to list.
		if (this.#kind === 'overview' && this.#admin && this.#builderUrl && this.#builderBoards === null) await this.#loadBuilder();
		this.#draw();
	}

	async #loadBuilder() {
		const end = await this.#stream('builder_boards', {});
		const bad = end.stage !== 'complete';
		this.#builderErr = bad ? end.message || 'The Device Builder did not answer.' : '';
		this.#builderBoards = bad ? [] : (end.data?.boards ?? []);
		if (!bad) this.#builderOpen = !!end.data?.builder_open;
		// It wants a sign-in (given a password since, or the one here is
		// wrong): say so and open the sign-in, rather than leave it behind a
		// button.
		const why = !bad && end.data?.sign_in ? String(end.data.message || '') : '';
		if (why) {
			this.#builderErr = why.charAt(0).toUpperCase() + why.slice(1) + '.';
			this.#builderSignIn = true;
		}
	}

	async #setBuilder(url, username = '', password = '') {
		this.#busy = url ? 'Checking the Device Builder' : '';
		this.#draw();
		const end = await this.#stream('set_builder', { url, username, password });
		this.#busy = '';
		if (end.stage !== 'complete') return this.#say(end.message || 'The Device Builder could not be set.');
		this.#said = '';
		this.#builderSignIn = false;
		this.#builderBoards = null;
		await this.#load();
	}

	/** A streaming action, followed to its end; resolves with the end event. */
	async #stream(action, params, onProgress) {
		const h = this.#host;
		if (!h.stream) {
			// An app too old to follow a stream gets only "accepted"; say so
			// rather than take that for the answer.
			const r = await h.action(action, params);
			if (!r.ok) return { stage: 'error', message: r.error };
			if (r.data?.status === 'error') return { stage: 'error', message: r.data.error };
			if (r.data?.status === 'accepted')
				return { stage: 'error', message: 'This needs a newer homeCore app. Update the app and try again.' };
			return { stage: 'complete', data: r.data };
		}
		const items = [];
		const run = h.stream(action, params, (e) => {
			if (e.stage === 'progress') onProgress?.(e.message);
			if (e.stage === 'item' && e.data) items.push(e.data);
		});
		const end = await run.done;
		end.items = items;
		return end;
	}

	#click(e) {
		const b = e.target.closest('button[data-do]');
		if (!b) return;
		const id = b.dataset.id;
		const board = this.#boards.find((x) => x.id === id);
		switch (b.dataset.do) {
			case 'open-device':
				return this.#host.ui.openDevice(b.dataset.device);
			case 'go-devices':
				return this.#host.ui.navigate(devicesHref(this.#host, b.dataset.chip));
			case 'add':
				this.#form = { name: '', host: '', port: 6053, key: '' };
				this.#said = '';
				break;
			case 'add-found': {
				const f = this.#found?.[Number(b.dataset.i)];
				this.#form = { name: f?.name ?? '', host: f?.host ?? '', port: f?.port ?? 6053, key: '' };
				this.#said = '';
				break;
			}
			case 'change':
				this.#form = { id, name: board?.name ?? '', host: board?.host ?? '', port: board?.port ?? 6053, key: '' };
				this.#said = '';
				break;
			case 'builder-add': {
				const x = this.#builderBoards?.[Number(b.dataset.i)];
				const addr = x?.ip || (x?.address && !x.address.endsWith('.local') ? x.address : '');
				this.#form = { from: x?.configuration, fromName: x?.name, name: '', host: addr };
				this.#said = '';
				break;
			}
			case 'builder-use': {
				const v = (n) => this.shadowRoot.querySelector(`[name=${n}]`)?.value ?? '';
				return this.#setBuilder(v('builder').trim(), v('builder-user').trim(), v('builder-pass'));
			}
			case 'builder-signin':
				this.#builderSignIn = !this.#builderSignIn;
				return this.#draw();
			case 'builder-save': {
				const v = (n) => this.shadowRoot.querySelector(`[name=${n}]`)?.value ?? '';
				return this.#setBuilder(this.#builderUrl, v('builder-user').trim(), v('builder-pass'));
			}
			case 'builder-stop':
				return this.#setBuilder('');
			case 'builder-refresh':
				this.#builderBoards = null;
				return this.#load();
			case 'cancel':
				this.#form = null;
				this.#said = '';
				break;
			case 'remove':
				return this.#remove(board);
			case 'allow':
				return this.#allow(board);
			case 'install':
				return this.#install(board);
			case 'discover':
				return this.#discover();
		}
		this.#draw();
	}

	#read() {
		const f = this.shadowRoot.querySelector('form');
		const v = (n) => f.querySelector(`[name=${n}]`)?.value.trim() ?? '';
		return { name: v('name'), host: v('host'), port: Number(v('port')) || 6053, key: v('key') };
	}

	async #save() {
		const v = this.#read();
		const editing = this.#form?.id;
		const from = this.#form?.from;
		this.#form = { ...this.#form, ...v };
		if (!v.host) return this.#say('Give the board\'s address.');
		if (!editing && !from && !v.key) return this.#say('Give the board\'s encryption key, from api: encryption: key: in its YAML.');
		this.#busy = editing ? 'Saving' : 'Connecting';
		this.#said = '';
		this.#draw();
		let action = editing ? 'update_board' : 'add_board';
		let params = { host: v.host, port: v.port, name: v.name };
		if (v.key) params.key = v.key;
		if (editing) params.id = editing;
		if (from) {
			action = 'add_from_builder';
			params = { configuration: from, host: v.host, name: v.name };
			this.#builderBoards = null;
		}
		const end = await this.#stream(action, params, (m) => {
			this.#busy = m || this.#busy;
			this.#draw();
		});
		this.#busy = '';
		if (end.stage === 'complete' && end.data?.status !== 'error') {
			this.#form = null;
			this.#bad = false;
			this.#said = editing ? 'Saved.' : `Added ${end.data?.board_name ?? 'the board'}. Its devices appear in homeCore as it reports.`;
			await this.#load();
			return;
		}
		this.#say(end.message || end.data?.error || 'That didn\'t work.');
	}

	#say(text, bad = true) {
		this.#said = text;
		this.#bad = bad;
		this.#busy = '';
		this.#draw();
	}

	async #remove(board) {
		if (!board) return;
		const who = board.name || board.board_name || board.host;
		const ok = await this.#host.ui.confirm({
			title: `Remove ${who}?`,
			body: 'The board itself is not changed, and you can add it again.',
			lost: [`Its ${board.devices} device${board.devices === 1 ? '' : 's'} in homeCore`, 'Automations using them stop working'],
			go: 'Remove',
			danger: true
		});
		if (!ok) return;
		const end = await this.#stream('remove_board', { id: board.id });
		this.#bad = end.stage !== 'complete';
		this.#said = this.#bad ? end.message || `Couldn't remove ${who}.` : `Removed ${who}.`;
		await this.#load();
	}

	async #allow(board) {
		if (!board) return;
		const on = !board.allow_actions;
		const who = board.name || board.board_name || board.host;
		if (on) {
			const ok = await this.#host.ui.confirm({
				title: `Let ${who} control homeCore devices?`,
				body: 'Its YAML\'s homeassistant.action can then turn devices on and off, and send any command, to any device. Allow it only for a board whose YAML you wrote.',
				go: 'Allow'
			});
			if (!ok) return;
		}
		const end = await this.#stream('update_board', { id: board.id, allow_actions: on });
		this.#bad = end.stage !== 'complete';
		this.#said = this.#bad ? end.message || 'That didn\'t work.' : on ? `${who} may control homeCore devices.` : `${who} may no longer control homeCore devices.`;
		await this.#load();
	}

	async #install(board) {
		if (!board?.firmware) return;
		const who = board.name || board.board_name || board.host;
		const fw = board.firmware;
		const ok = await this.#host.ui.confirm({
			title: `Install new firmware on ${who}?`,
			body: `The Device Builder builds it from ${fw.configuration} with ESPHome ${fw.esphome || ''} and installs it over the air. A first build can take several minutes.`,
			lost: [`${who} restarts and is offline for a minute or so`],
			go: 'Install'
		});
		if (!ok) return;
		this.#installing[board.id] = 'Starting';
		this.#draw();
		const end = await this.#stream('install_firmware', { id: board.id }, (m) => {
			this.#installing[board.id] = m || this.#installing[board.id];
			if (!this.#typing()) this.#draw();
		});
		delete this.#installing[board.id];
		this.#bad = end.stage !== 'complete';
		this.#said = this.#bad
			? `${who}: ${end.message || 'the install didn\'t work.'}`
			: `${who} now runs ESPHome ${end.data?.esphome_version ?? ''}.`;
		await this.#load();
	}

	#firmware(b, admin) {
		const fw = b.firmware;
		if (!fw) return '';
		const doing = this.#installing[b.id] ?? (fw.status === 'installing' ? fw.step || 'Installing' : '');
		const tag = {
			available: ['on', `ESPHome ${esc(fw.esphome)} is out`],
			changed: ['on', 'YAML changed since install'],
			failed: ['bad', 'Last install failed'],
			installing: ['info', 'Installing firmware'],
			up_to_date: ['good', 'Firmware up to date']
		}[doing ? 'installing' : fw.status] ?? ['off', esc(fw.status)];
		const can = admin && !doing && b.status === 'connected';
		return `<span class="hc-state ${tag[0]}">${tag[1]}</span>
				${doing ? `<span class="hc-small">${esc(doing)}</span>` : ''}
				${fw.status === 'failed' && fw.failure && !doing ? `<p class="err">${esc(fw.failure)}</p>` : ''}
				${can ? `<span class="row"><button class="hc-btn small" data-do="install" data-id="${esc(b.id)}">${fw.status === 'up_to_date' ? 'Install again' : 'Install firmware'}</button></span>` : ''}`;
	}

	async #setDiscovery(on) {
		const r = await this.#host.action('set_discovery', { enabled: on });
		this.#bad = !r.ok;
		if (!r.ok) this.#said = r.error;
		this.#found = null;
		await this.#load();
	}

	async #discover() {
		this.#busy = 'Listening for boards';
		this.#found = null;
		this.#draw();
		const end = await this.#stream('discover', {});
		this.#busy = '';
		if (end.stage === 'complete') this.#found = end.items ?? [];
		else this.#bad = true;
		if (end.stage !== 'complete') this.#said = end.message || 'Looking for boards didn\'t work.';
		this.#draw();
	}

	// ── What a board provides ────────────────────────────────────────────

	/**
	 * The homeCore devices a board provides, its own first. Its own is the one
	 * named for its node; the rest say so (`parent_device_id`), or, registered
	 * before they did, are among the ids the plugin keeps for it or carry its
	 * node at the start of theirs.
	 */
	#devicesOf(b) {
		if (!b.node) return { own: undefined, kids: [] };
		const all = this.#devices;
		const own = all.find((d) => !d.parent_device_id && d.device_id.endsWith(`.${b.node}`));
		const ownId = own?.device_id ?? `${this.#host.pluginId.replace(/^plugin\./, '')}.${b.node}`;
		const kept = new Set(Object.keys(b.keys ?? {}));
		// A board named "atom" must not take "atom-b"'s: the longest node that fits wins.
		const nodes = this.#boards.map((x) => x.node).filter(Boolean);
		const starts = (d) => {
			const local = d.device_id.slice(d.device_id.indexOf('.') + 1);
			const fits = nodes.filter((n) => local.startsWith(`${n}_`)).sort((x, y) => y.length - x.length)[0];
			return fits === b.node;
		};
		const kids = all.filter((d) => d !== own && (d.parent_device_id ? d.parent_device_id === ownId : kept.has(d.device_id) || starts(d)));
		const label = (d) => this.#host.devices.label(d);
		// An order that stays whatever the list is sorted by: by kind, then name.
		kids.sort((x, y) => kindWords(x).localeCompare(kindWords(y)) || label(x).localeCompare(label(y)) || x.device_id.localeCompare(y.device_id));
		return { own, kids };
	}

	/**
	 * What to draw: a group per board, in the list tools' order, each with the
	 * devices it provides that are to be shown, then the devices with no board
	 * here. The tools are given every device as a row of its own (a board, a
	 * device a board provides, or one with no board), so they count and find
	 * devices; a board added but not in homeCore's list yet is a row too. A
	 * board shows when it or a device of its matches: all its devices when the
	 * board itself matches, else only the ones that do. A sort orders the
	 * boards, and a device goes where its board goes.
	 */
	#groups() {
		const tools = this.#tools;
		const label = (d) => this.#host.devices.label(d);
		const of = new Map(this.#boards.map((b) => [b, this.#devicesOf(b)]));
		const rows = [];
		const taken = new Set();
		for (const b of this.#boards) {
			const { own, kids } = of.get(b);
			rows.push({ b, d: own });
			if (own) taken.add(own.device_id);
			for (const d of kids) {
				rows.push({ b, d, kid: true });
				taken.add(d.device_id);
			}
		}
		// A device whose board is not among the plugin's: by itself, so none is left out.
		// Not before the plugin has answered: every device would look like one.
		if (this.#loaded && !this.#error) for (const d of this.#devices) if (!taken.has(d.device_id)) rows.push({ d });
		const group = (found) => {
			const out = [];
			const at = new Map();
			const hit = new Set(found.filter((x) => x.kid).map((x) => x.d));
			for (const r of found) {
				if (!r.b) {
					out.push({ d: r.d });
					continue;
				}
				if (at.has(r.b)) continue;
				const { own, kids } = of.get(r.b);
				const whole = found.some((x) => x.b === r.b && !x.kid);
				const g = { b: r.b, own, of: kids.length, kids: whole ? kids : kids.filter((d) => hit.has(d)) };
				at.set(r.b, g);
				out.push(g);
			}
			return out;
		};
		// An app from before the list tools: the whole list, as the plugin gives it.
		if (typeof tools?.view !== 'function') return { groups: group(rows), total: rows.length };
		const chips = kindChips(rows.filter((r) => r.kid || !r.b).map((r) => r.d));
		const chipsKey = chips.map((c) => c.id).join(' ');
		if (chipsKey !== this.#chipsKey) {
			this.#chipsKey = chipsKey;
			tools.chips = [CHIPS[0], ...chips, ...CHIPS.slice(1)];
		}
		const isBoard = (r) => !!r.b && !r.kid;
		const own = (r) => (r.b ? of.get(r.b).own : r.d);
		const heard = (r) => {
			const at = Date.parse(own(r)?.last_seen ?? '');
			return Number.isFinite(at) ? -at : undefined;
		};
		const found = tools.view(rows, {
			text: (r) =>
				isBoard(r)
					? [
							boardName(r.b),
							'Board',
							r.b.board_name,
							r.b.node,
							r.b.model,
							r.d?.manufacturer,
							r.d?.room,
							r.b.host,
							r.b.esphome_version ? `ESPHome ${r.b.esphome_version}` : '',
							(TAG[r.b.status] ?? [])[1],
							...(r.d ? [label(r.d)] : [])
						]
					: [label(r.d), r.d.name, kindWords(r.d), r.d.room, r.d.model, r.d.manufacturer, nowWords(this.#host, r.d)[1]],
			chips: {
				boards: isBoard,
				...Object.fromEntries(chips.map((c) => [c.id, (r) => !isBoard(r) && kindChip(r.d) === c.id])),
				update: (r) => isBoard(r) && fwWaiting(r.b),
				offline: rowOffline,
				failed: (r) => isBoard(r) && r.b.firmware?.status === 'failed'
			},
			sorts: {
				trouble: (r) => (r.b ? boardRank(r.b) : r.d.available === false ? 1 : 5),
				name: (r) => (r.b ? boardName(r.b) : label(r.d)),
				room: (r) => own(r)?.room,
				heard,
				address: (r) => (r.b ? addressKey(r.b) : undefined),
				count: (r) => (r.b ? -(r.b.devices || 0) : undefined)
			},
			name: (r) => (r.b ? boardName(r.b) : label(r.d))
		}).rows;
		return { groups: group(found), total: rows.length };
	}

	// ── Drawing ──────────────────────────────────────────────────────────

	#draw() {
		if (!this.shadowRoot.firstChild) return;
		if (this.#kind === 'devices') this.#drawDevices();
		else {
			this.#drawWall();
			this.#drawOverview();
		}
	}

	/**
	 * Overview's boards, drawn: each with its light, its firmware and what its
	 * devices say now. Its own part of the page, written only when what it says
	 * changed, so a reading that moves never touches the forms under it.
	 */
	#drawWall() {
		const box = this.shadowRoot.getElementById('wall');
		if (!box) return;
		const boards = [...this.#boards].sort((x, y) => boardRank(x) - boardRank(y) || boardName(x).localeCompare(boardName(y)));
		const html = boards.length
			? `<section class="hc-panel">
		<div class="hc-panel-head"><h2>Boards</h2><span class="hc-small">Each board and what its devices say now. Open one for its own page.</span></div>
		<div class="hc-panel-body"><div class="wall">${boards.map((b) => {
			const [tone, word] = TAG[b.status] ?? ['off', b.status];
			const { own, kids } = this.#devicesOf(b);
			const sub = [b.model, b.esphome_version ? `ESPHome ${b.esphome_version}` : '', own?.room].filter(Boolean).map(esc).join(' · ');
			const top = `${PCB}<span class="bd-words"><b>${esc(boardName(b))}</b>${sub ? `<span class="hc-small">${sub}</span>` : ''}<span class="hc-state ${tone}">${esc(word)}</span></span>`;
			const more = kids.length - KIDS_SHOWN;
			return `<div class="bd ${tone}">
				${own ? `<button class="bd-top" data-do="open-device" data-device="${esc(own.device_id)}">${top}</button>` : `<button class="bd-top" data-do="go-devices" data-chip="">${top}</button>`}
				${b.error ? `<p class="err">${esc(b.error)}</p>` : ''}
				${kids.length ? `<div class="kids">${kids.slice(0, KIDS_SHOWN).map((d) => {
					const [t, w] = nowWords(this.#host, d);
					return `<button class="kid ${t}" data-do="open-device" data-device="${esc(d.device_id)}"><span>${esc(this.#host.devices.label(d))}</span><b>${esc(w.replace(/^[a-z0-9 ]+: /, ''))}</b></button>`;
				}).join('')}${more > 0 ? `<button class="kid" data-do="go-devices" data-chip=""><span>and ${more} more</span></button>` : ''}</div>` : `<span class="hc-small">${b.status === 'connected' ? 'It provides no devices yet.' : 'Its devices show once it connects.'}</span>`}
			</div>`;
		}).join('')}</div></div>
	</section>`
			: '';
		if (html === this.#wallHtml) return;
		this.#wallHtml = html;
		box.innerHTML = html;
	}

	/** What the plugin said, what is going on, and what just happened. */
	#noticesHtml() {
		return `
	${this.#error ? `<div class="hc-notice bad" role="alert"><span class="hc-notice-text">${esc(this.#error)}<span class="hc-small">${this.#boards.length ? 'This is as last read. ' : ''}Asking again every few seconds.</span></span></div>` : ''}
	${this.#busy ? `<p class="hc-small" role="status">${esc(this.#busy)}</p>` : ''}
	${this.#said ? (this.#bad ? `<div class="hc-notice bad" role="alert"><span class="hc-notice-text">${esc(this.#said)}</span></div>` : `<div class="hc-notice" role="status"><span class="hc-notice-text">${esc(this.#said)}</span></div>`) : ''}`;
	}

	/** The form that adds or changes a board, while one is open. */
	#formHtml() {
		const f = this.#form;
		if (!f) return '';
		const editing = f.id;
		return `<section class="hc-panel">
		<div class="hc-panel-head"><h2>${editing ? 'Change the board' : f.from ? `Add ${esc(f.fromName)} from the Device Builder` : 'Add a board'}</h2></div>
		<div class="hc-panel-body"><form autocomplete="off">
		<label class="hc-field"><span class="hc-label">Name</span><input class="hc-input" name="name" maxlength="64" value="${esc(f.name)}"><span class="hc-small">Optional. The board's own name otherwise.</span></label>
		${f.from ? `<label class="hc-field"><span class="hc-label">Address</span><input class="hc-input" name="host" placeholder="192.168.1.40" value="${esc(f.host)}" required><span class="hc-small">Its IP address. A fixed one from your router is best. The key and port come from its YAML in the Device Builder.</span></label>` : `<div class="two">
			<label class="hc-field"><span class="hc-label">Address</span><input class="hc-input" name="host" placeholder="192.168.1.40" value="${esc(f.host)}" required></label>
			<label class="hc-field"><span class="hc-label">Port</span><input class="hc-input" name="port" inputmode="numeric" value="${esc(f.port)}"></label>
		</div>
		<label class="hc-field"><span class="hc-label">Encryption key</span>
			<input class="hc-input" name="key" type="password" autocomplete="new-password" spellcheck="false" value="${esc(f.key)}"><span class="hc-small">${editing ? 'Leave empty to keep it.' : 'From api: encryption: key: in its YAML.'}</span></label>`}
		<div class="row">
			<button class="hc-btn go" type="submit" ${this.#busy ? 'disabled' : ''}>${editing ? 'Save' : 'Connect and add'}</button>
			<button class="hc-btn quiet" type="button" data-do="cancel">Cancel</button>
		</div>
		</form></div>
	</section>`;
	}

	// ── Devices: the boards ──────────────────────────────────────────────

	#drawDevices() {
		const $ = (id) => this.shadowRoot.getElementById(id);
		const admin = this.#admin;
		$('top').innerHTML = this.#noticesHtml().trim();
		// The list's actions, at the tools' right. Drawn again only when they change.
		const acts = admin
			? `${this.#discovery ? '<button class="hc-btn" data-do="discover">Look for boards</button>' : ''}<button class="hc-btn go" data-do="add">Add a board</button>`
			: '';
		if ($('acts').innerHTML !== acts) $('acts').innerHTML = acts;
		$('form').innerHTML = this.#formHtml();
		$('found').innerHTML = this.#found ? `<section class="hc-panel">
		<div class="hc-panel-head"><h2>Found on the network</h2><span class="hc-small">${this.#found.length} answered</span></div>
		${this.#found.length ? `<ul class="hc-list">${this.#found.map((x, i) => `<li class="hc-item">
			<span class="hc-item-body name"><b>${esc(x.name)}</b><span class="hc-small">${esc(x.host)}:${esc(x.port)}${x.version ? ` · ESPHome ${esc(x.version)}` : ''}${x.encrypted ? '' : ' · no encryption key set'}</span></span>
			${x.added ? '<span class="hc-state good">Added</span>' : `<button class="hc-btn small" data-do="add-found" data-i="${i}">Add</button>`}
		</li>`).join('')}</ul>` : '<div class="hc-empty"><strong>No boards answered</strong><span>The plugin runtime may not be on the host\'s network. Add boards by address instead.</span></div>'}
	</section>` : '';
		this.#drawBoards();
	}

	#drawBoards() {
		const box = this.shadowRoot.getElementById('boards');
		if (!box) return;
		const admin = this.#admin;
		const boards = this.#boards;
		const cols = admin ? 6 : 5;
		const { groups, total } = this.#groups();
		const line = (d, what) => {
			const [t, w] = nowWords(this.#host, d);
			return `<li class="hc-item"><span class="hc-item-body name"><button class="link" data-do="open-device" data-device="${esc(d.device_id)}">${esc(this.#host.devices.label(d))}</button><span class="hc-small">${esc([what ?? kindWords(d), d.room].filter(Boolean).join(' · '))}</span></span>${t ? `<span class="hc-state ${t}">${esc(w)}</span>` : `<span>${esc(w)}</span>`}</li>`;
		};
		const body = groups.filter((g) => g.b).map(({ b, own, kids, of }) => {
			const [tone, word] = TAG[b.status] ?? ['off', b.status];
			const heard = own?.last_seen ? ago(own.last_seen) : '';
			// What the board's own device says, where it is answering: the Now column says when it is not.
			const says = own && own.available !== false ? nowWords(this.#host, own)[1] : '';
			const sub = [b.node, b.model, own?.room, heard ? `heard ${heard}` : '', says].filter(Boolean).map(esc).join(' · ');
			const name = esc(boardName(b));
			const missing = (b.devices || 0) - (own ? 1 : 0) - of;
			const head = kids.length < of ? `${kids.length} of ${of} devices it provides` : 'Devices it provides';
			return `<tr>
					<td data-label="Board"><span class="name">${own ? `<button class="link" data-do="open-device" data-device="${esc(own.device_id)}">${name}</button>` : `<b>${name}</b>`}
						<span class="hc-small">${sub}</span>
						${b.skipped?.length ? `<span class="hc-small">Not shown in homeCore yet: ${esc(b.skipped.join(', '))}</span>` : ''}
						${b.reads?.length ? `<span class="hc-small">Reads from homeCore: ${esc(b.reads.join(', '))}</span>` : ''}
						${b.allow_actions ? '<span class="hc-small">May control homeCore devices</span>' : b.refused ? `<p class="err">It asked to run ${esc(b.refused)}, but may not control homeCore devices.</p>` : ''}</span></td>
					<td data-label="Now"><span class="hc-state ${tone}">${esc(word)}</span>${b.error ? `<p class="err">${esc(b.error)}</p>` : ''}</td>
					<td data-label="Address">${esc(b.host)}:${esc(b.port)}</td>
					<td data-label="Firmware"><span class="name">${b.esphome_version ? `<span>ESPHome ${esc(b.esphome_version)}</span>` : '<span class="hc-small">Not reported</span>'}${this.#firmware(b, admin)}</span></td>
					<td data-label="Devices">${b.devices || 0}</td>
					${admin ? `<td class="end"><span class="row acts"><button class="hc-btn small" data-do="change" data-id="${esc(b.id)}">Change</button><button class="hc-btn small" data-do="allow" data-id="${esc(b.id)}">${b.allow_actions ? 'Stop it controlling devices' : 'Let it control devices'}</button><button class="hc-btn small quiet danger" data-do="remove" data-id="${esc(b.id)}">Remove</button></span></td>` : ''}
				</tr>${of || missing > 0 ? `<tr class="kids"><td colspan="${cols}" data-label="">
					${of ? `<span class="hc-small kids-head">${head}</span>` : ''}
					${kids.length ? `<ul class="hc-list" aria-label="Devices ${name} provides">${kids.map((d) => line(d)).join('')}</ul>` : ''}
					${missing > 0 ? `<span class="hc-small">${of || own ? `${missing} more not in homeCore's list yet.` : 'Its devices are not in homeCore\'s list yet. They appear as the board reports.'}</span>` : ''}
				</td></tr>` : ''}`;
		}).join('');
		// Devices whose board is not among the plugin's: by themselves, under the boards.
		const alone = groups.filter((g) => !g.b);
		const aloneHtml = alone.length ? `<section class="hc-panel">
		<div class="hc-panel-head"><h2>Without a board</h2><span class="hc-small">Devices in homeCore whose board is not in the list</span></div>
		<ul class="hc-list">${alone.map((g) => line(g.d)).join('')}</ul>
	</section>` : '';
		const empty = !this.#loaded
			? '<div class="hc-empty"><span>Asking the plugin</span></div>'
			: this.#error
				? ''
				: `<div class="hc-empty"><strong>No ESPHome boards have been added yet</strong><span>${admin ? `Add one with its address and API encryption key${this.#discovery ? ', or look for boards on the network' : ''}. With a Device Builder set on Overview, its boards are added there without copying keys.` : 'An admin adds one with its address and API encryption key.'}</span></div>`;
		// Nothing drawn for an empty result: the tools say "Nothing matches".
		if (total && !groups.length) return void (box.innerHTML = '');
		const shown = groups.some((g) => g.b);
		// Only devices with no board match: the boards' panel would say there are none.
		if (!shown && boards.length) return void (box.innerHTML = aloneHtml);
		box.innerHTML = `<section class="hc-panel">
		<div class="hc-panel-head"><h2>Boards</h2>${boards.length ? `<span class="hc-small">Open a board, or a device it provides, for its own page</span>` : `<a class="hc-small" href="${DOCS}" target="_blank" rel="noopener">How to add one</a>`}</div>
		${shown ? `<table class="hc-data hc-table">
			<thead><tr><th scope="col" data-sort="name">Board</th><th scope="col" data-sort="trouble">Now</th><th scope="col" data-sort="address">Address</th><th scope="col">Firmware</th><th scope="col" data-sort="count">Devices</th>${admin ? '<th scope="col" class="end">Change</th>' : ''}</tr></thead>
			<tbody>${body}</tbody>
		</table>` : empty}
	</section>${aloneHtml}`;
	}

	// ── Overview ─────────────────────────────────────────────────────────

	#drawOverview() {
		const admin = this.#admin;
		const boards = this.#boards;
		const f = this.#form;
		const online = boards.filter((b) => b.status === 'connected').length;
		const away = boards.length - online;
		const waiting = boards.filter(fwWaiting).length;
		const failed = boards.filter((b) => b.firmware?.status === 'failed').length;
		const stat = (label, value, note, bad = false) =>
			`<div class="hc-stat${bad ? ' bad' : ''}"><span class="hc-eyebrow">${esc(label)}</span><span class="hc-stat-value">${esc(value)}</span><span class="hc-small">${esc(note)}</span></div>`;
		const builderNote = !this.#builderUrl
			? 'Add its boards without copying keys'
			: this.#builderOpen
				? 'It has no password'
				: this.#builderUser
					? `As ${this.#builderUser}`
					: 'No sign-in needed';
		// What needs a look, each with the way to it. The boards themselves are on Devices.
		const go = (chip, words) => (this.#older ? '' : `<button class="hc-btn small" data-do="go-devices" data-chip="${chip}">${words}</button>`);
		const names = (list) => esc(list.slice(0, 3).map(boardName).join(', ')) + (list.length > 3 ? ` and ${list.length - 3} more` : '');
		const where = this.#older ? 'below' : 'on Devices';
		const needs = [
			away ? `<div class="hc-notice bad" role="status"><span class="hc-notice-text"><strong>${away === 1 ? '1 board is not connected' : `${away} boards are not connected`}</strong><span class="hc-small">${names(boards.filter((b) => b.status !== 'connected'))}</span></span>${go('offline', away === 1 ? 'See it' : 'See them')}</div>` : '',
			failed ? `<div class="hc-notice bad" role="status"><span class="hc-notice-text"><strong>${failed === 1 ? 'A firmware install failed' : `${failed} firmware installs failed`}</strong><span class="hc-small">${names(boards.filter((b) => b.firmware?.status === 'failed'))}</span></span>${go('failed', failed === 1 ? 'See it' : 'See them')}</div>` : '',
			waiting ? `<div class="hc-notice" role="status"><span class="hc-notice-text"><strong>${waiting === 1 ? '1 board has firmware to install' : `${waiting} boards have firmware to install`}</strong><span class="hc-small">${names(boards.filter(fwWaiting))}</span></span>${go('update', waiting === 1 ? 'See it' : 'See them')}</div>` : '',
			this.#loaded && !this.#error && !boards.length ? `<div class="hc-notice" role="status"><span class="hc-notice-text"><strong>No ESPHome boards have been added yet</strong><span class="hc-small">${admin ? `Add one with its address and API encryption key ${where}, or from the Device Builder here.` : 'An admin adds one with its address and API encryption key.'} <a href="${DOCS}" target="_blank" rel="noopener">How to add one</a></span></span>${admin ? go('', 'Add a board') : ''}</div>` : ''
		].join('');
		this.shadowRoot.getElementById('main').innerHTML = `
	<section class="hc-stats" aria-label="ESPHome at a glance">
		${stat('Boards', boards.length, boards.length ? `${boards.reduce((n, b) => n + (b.devices || 0), 0)} devices in homeCore` : 'None added yet')}
		${stat('Online', boards.length ? `${online} of ${boards.length}` : '0', away ? `${away} not connected` : boards.length ? 'All connected' : 'Nothing to reach', away > 0)}
		${stat('Device Builder', this.#builderUrl ? (this.#builderUser ? 'Signed in' : 'In use') : 'Not used', builderNote, !!this.#builderUrl && this.#builderOpen)}
		${stat('Finding boards', this.#discovery ? 'On' : 'Off', this.#discovery ? 'Listens on the network' : 'Boards are added by address')}
	</section>
	${this.#noticesHtml()}
	${needs}
	${f ? this.#formHtml() : ''}
	${admin ? `<section class="hc-panel">
		<div class="hc-panel-head"><h2>Device Builder</h2>${this.#builderUrl ? `<span class="row"><button class="hc-btn small" data-do="builder-refresh">Refresh</button><button class="hc-btn small" data-do="builder-signin">${this.#builderUser ? 'Change sign-in' : 'Sign in'}</button><button class="hc-btn small quiet" data-do="builder-stop">Stop using it</button></span>` : '<span class="hc-small">Add its boards without copying keys</span>'}</div>
		${this.#builderUrl ? `<div class="hc-panel-body">
			<span class="row"><span class="hc-small">${esc(this.#builderUrl)}${this.#builderUser ? ` · signed in as ${esc(this.#builderUser)}` : ''}</span>${this.#builderOpen ? '<span class="hc-state tag bad" title="Anyone on your network can open it, read every board\'s key and your Wi-Fi password, and install firmware. Give it a password: see the notice.">No password</span>' : ''}</span>
			${this.#builderErr ? `<p class="err">${esc(this.#builderErr)}</p>` : ''}
			${this.#builderSignIn ? `<div class="row">
				<input class="hc-input" name="builder-user" placeholder="Username" aria-label="Device Builder username" autocomplete="off" value="${esc(this.#builderUser)}">
				<input class="hc-input" name="builder-pass" type="password" placeholder="${this.#builderUser ? 'Password (empty keeps it)' : 'Password'}" aria-label="Device Builder password" autocomplete="new-password">
				<button class="hc-btn go" data-do="builder-save">Save</button></div>
				<span class="hc-small">Empty username for a Device Builder without a password.</span>` : ''}
		</div>
		${(this.#builderBoards ?? []).length ? `<ul class="hc-list">${this.#builderBoards.map((x, i) => `<li class="hc-item">
			<span class="hc-item-body name"><b>${esc(x.name)}</b><span class="hc-small">${esc(x.configuration)}${x.ip ? ` · ${esc(x.ip)}` : ''}${x.encrypted ? '' : ' · no encryption key set'}</span></span>
			${x.added ? '<span class="hc-state good">Added</span>' : `<button class="hc-btn small" data-do="builder-add" data-i="${i}" ${x.encrypted ? '' : 'disabled'}>Add</button>`}
		</li>`).join('')}</ul>` : ''}
		${this.#builderBoards && !this.#builderBoards.length && !this.#builderErr ? '<div class="hc-empty"><strong>No boards in the Device Builder yet</strong></div>' : ''}` : `<div class="hc-panel-body"><div class="row">
			<input class="hc-input" name="builder" placeholder="http://192.168.1.5:6052" aria-label="Device Builder address" value="${esc(this.#builderHere)}">
			<input class="hc-input" name="builder-user" placeholder="Username, if it has one" aria-label="Device Builder username" autocomplete="off">
			<input class="hc-input" name="builder-pass" type="password" placeholder="Password" aria-label="Device Builder password" autocomplete="new-password">
			<button class="hc-btn" data-do="builder-use">Use the Device Builder</button></div></div>`}
	</section>
	<section class="hc-panel"><div class="hc-panel-body"><label class="sw">
		<span><b>Find boards on the network</b><span class="hc-small">${this.#discovery ? `On. Needs the plugin runtime on the host's network. "Look for boards" is ${where}.` : 'Off. Boards are added by address.'}</span></span>
		<input type="checkbox" role="switch" class="hc-switch" data-do="discovery" ${this.#discovery ? 'checked' : ''}>
	</label></div></section>` : ''}`;
	}
}

class EspHomePage extends EspHomeScreen {
	constructor() {
		super('overview');
	}
}
class EspHomeDevices extends EspHomeScreen {
	constructor() {
		super('devices');
	}
}

if (!customElements.get('hc-esphome-page')) customElements.define('hc-esphome-page', EspHomePage);
if (!customElements.get('hc-esphome-devices')) customElements.define('hc-esphome-devices', EspHomeDevices);
