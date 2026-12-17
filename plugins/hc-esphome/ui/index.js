// hc-esphome's page (slot plugin.page): the boards added, how each is doing,
// and adding, changing or removing one. Plain JS, no build step.
//
// A board's key goes to the plugin and never comes back: the page only knows
// whether a board has one.

const DOCS = 'https://homecore.io/docs/plugins/esphome';

const CSS = `
:host { display: block; }
.page { display: flex; flex-direction: column; gap: 18px; }
.top { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; }
.top h2 { margin: 0; font-size: 20px; }
.boards { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 12px; }
.board { padding: 14px 16px; display: flex; flex-direction: column; gap: 8px; }
.board .head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.board b { font-size: 16px; }
.facts { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 13px; }
.err { color: var(--alert, #b42318); font-size: 14px; margin: 0; }
form { display: grid; gap: 10px; padding: 16px; max-width: 520px; }
form label { display: grid; gap: 4px; font-size: 14px; font-weight: 600; }
form input { height: 38px; padding: 0 10px; border-radius: 10px; border: 1px solid var(--line, #ccc);
	background: var(--surface, #fff); color: var(--ink, #111); font: inherit; }
.two { display: grid; grid-template-columns: 1fr 110px; gap: 10px; }
.row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.said { font-size: 14px; }
.found { padding: 8px 16px; }
.found .line { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 0;
	border-top: 1px solid var(--card-line, #e5e5e5); }
.found .line:first-child { border-top: none; }
a { color: var(--accent, #9a4a07); }
`;

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const TAG = { connected: ['good', 'Connected'], connecting: ['', 'Connecting'], offline: ['warn', 'Offline'], error: ['bad', 'Not connecting'] };

const FIELD = 'height:36px;padding:0 10px;border-radius:10px;border:1px solid var(--line,#ccc);background:var(--surface,#fff);color:var(--ink,#111)';

class EspHomePage extends HTMLElement {
	#host;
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

	constructor() {
		super();
		this.attachShadow({ mode: 'open' });
	}

	set host(h) {
		if (this.#host === h) return;
		this.#host = h;
		const own = new CSSStyleSheet();
		own.replaceSync(CSS);
		this.shadowRoot.adoptedStyleSheets = h?.theme?.sheet ? [h.theme.sheet, own] : [own];
		this.shadowRoot.addEventListener('click', (e) => this.#click(e));
		this.shadowRoot.addEventListener('submit', (e) => {
			e.preventDefault();
			this.#save();
		});
		this.#load();
	}
	get host() {
		return this.#host;
	}

	connectedCallback() {
		clearInterval(this.#timer);
		// Not while something is being typed: the redraw would wipe it.
		this.#timer = setInterval(() => !this.#form && !this.#typing() && this.#load(), 8000);
	}

	#typing() {
		return this.shadowRoot.activeElement?.matches?.('input') ?? false;
	}
	disconnectedCallback() {
		clearInterval(this.#timer);
		this.#unsub?.();
	}

	get #admin() {
		return !!this.#host?.me?.isAdmin;
	}

	async #load() {
		if (!this.#host) return;
		const r = await this.#host.query('boards');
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
		if (this.#admin && this.#builderUrl && this.#builderBoards === null) await this.#loadBuilder();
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
		this.#busy = url ? 'Checking the Device Builder…' : '';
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
			case 'discovery':
				return this.#setDiscovery(!this.#discovery);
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
		this.#busy = editing ? 'Saving…' : 'Connecting…';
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
		this.#installing[board.id] = 'Starting…';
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
		const doing = this.#installing[b.id] ?? (fw.status === 'installing' ? fw.step || 'Installing…' : '');
		const tag = {
			available: ['warn', `ESPHome ${esc(fw.esphome)} is out`],
			changed: ['warn', 'YAML changed since install'],
			failed: ['bad', 'Last install failed'],
			installing: ['', 'Installing firmware'],
			up_to_date: ['good', 'Firmware up to date']
		}[doing ? 'installing' : fw.status] ?? ['', esc(fw.status)];
		const can = admin && !doing && b.status === 'connected';
		return `<div class="row"><span class="hc-tag ${tag[0]}">${tag[1]}</span>${can ? `<button class="hc-pill" data-do="install" data-id="${esc(b.id)}">${fw.status === 'up_to_date' ? 'Install again' : 'Install firmware'}</button>` : ''}</div>
				${doing ? `<span class="hc-quiet">${esc(doing)}</span>` : ''}
				${fw.status === 'failed' && fw.failure && !doing ? `<p class="err">${esc(fw.failure)}</p>` : ''}`;
	}

	async #setDiscovery(on) {
		const r = await this.#host.action('set_discovery', { enabled: on });
		this.#bad = !r.ok;
		if (!r.ok) this.#said = r.error;
		this.#found = null;
		await this.#load();
	}

	async #discover() {
		this.#busy = 'Listening for boards…';
		this.#found = null;
		this.#draw();
		const end = await this.#stream('discover', {});
		this.#busy = '';
		if (end.stage === 'complete') this.#found = end.items ?? [];
		else this.#bad = true;
		if (end.stage !== 'complete') this.#said = end.message || 'Looking for boards didn\'t work.';
		this.#draw();
	}

	#draw() {
		const admin = this.#admin;
		const boards = this.#boards;
		const f = this.#form;
		const editing = f?.id;
		this.shadowRoot.innerHTML = `
<div class="page">
	<div class="top">
		<div>
			<h2>ESPHome boards</h2>
			<span class="hc-quiet">${boards.length ? `${boards.length} board${boards.length === 1 ? '' : 's'} · ${boards.filter((b) => b.status === 'connected').length} connected` : 'None added yet'} · <a href="${DOCS}" target="_blank" rel="noopener">How to add one</a></span>
		</div>
		${admin ? `<span class="row">
			${this.#discovery ? '<button class="hc-pill" data-do="discover">Look for boards</button>' : ''}
			<button class="hc-pill go" data-do="add">Add a board</button>
		</span>` : ''}
	</div>
	${this.#error ? `<p class="err">${esc(this.#error)}</p>` : ''}
	${this.#busy ? `<p class="said hc-quiet">${esc(this.#busy)}</p>` : ''}
	${this.#said ? `<p class="said${this.#bad ? ' err' : ''}">${esc(this.#said)}</p>` : ''}
	${f ? `<form class="hc-card" autocomplete="off">
		<b>${editing ? 'Change the board' : f.from ? `Add ${esc(f.fromName)} from the Device Builder` : 'Add a board'}</b>
		<label>Name <span class="hc-quiet">(optional; the board's own name otherwise)</span><input name="name" maxlength="64" value="${esc(f.name)}"></label>
		${f.from ? `<label>Address <span class="hc-quiet">(its IP address; a fixed one from your router is best)</span><input name="host" placeholder="192.168.1.40" value="${esc(f.host)}" required></label>
		<span class="hc-quiet">The key and port come from its YAML in the Device Builder.</span>` : `<div class="two">
			<label>Address<input name="host" placeholder="192.168.1.40" value="${esc(f.host)}" required></label>
			<label>Port<input name="port" inputmode="numeric" value="${esc(f.port)}"></label>
		</div>
		<label>Encryption key <span class="hc-quiet">${editing ? '(leave empty to keep it)' : '(api: encryption: key: in its YAML)'}</span>
			<input name="key" type="password" autocomplete="new-password" spellcheck="false" value="${esc(f.key)}"></label>`}
		<div class="row">
			<button class="hc-pill go" type="submit" ${this.#busy ? 'disabled' : ''}>${editing ? 'Save' : 'Connect and add'}</button>
			<button class="hc-pill" type="button" data-do="cancel">Cancel</button>
		</div>
	</form>` : ''}
	${this.#found ? `<div class="hc-card found">
		${this.#found.length ? this.#found.map((x, i) => `<div class="line">
			<span><b>${esc(x.name)}</b> <span class="hc-quiet">${esc(x.host)}:${esc(x.port)}${x.version ? ` · ESPHome ${esc(x.version)}` : ''}${x.encrypted ? '' : ' · no encryption key set'}</span></span>
			${x.added ? '<span class="hc-tag">Added</span>' : `<button class="hc-pill" data-do="add-found" data-i="${i}">Add</button>`}
		</div>`).join('') : '<p class="hc-quiet">No boards answered. The plugin runtime may not be on the host\'s network; add boards by address instead.</p>'}
	</div>` : ''}
	<div class="boards">
		${boards.map((b) => {
			const [tone, word] = TAG[b.status] ?? ['', b.status];
			return `<div class="hc-card board">
				<div class="head"><b>${esc(b.name || b.board_name || b.host)}</b><span class="hc-tag ${tone}">${word}</span></div>
				<div class="facts hc-quiet">
					<span>${esc(b.host)}:${esc(b.port)}</span>
					${b.node ? `<span>${esc(b.node)}</span>` : ''}
					${b.model ? `<span>${esc(b.model)}</span>` : ''}
					${b.esphome_version ? `<span>ESPHome ${esc(b.esphome_version)}</span>` : ''}
					<span>${b.devices} device${b.devices === 1 ? '' : 's'}</span>
				</div>
				${b.error ? `<p class="err">${esc(b.error)}</p>` : ''}
				${b.skipped?.length ? `<span class="hc-quiet">Not shown in homeCore yet: ${esc(b.skipped.join(', '))}</span>` : ''}
				${b.reads?.length ? `<span class="hc-quiet">Reads from homeCore: ${esc(b.reads.join(', '))}</span>` : ''}
				${this.#firmware(b, admin)}
				${b.allow_actions ? '<span class="hc-quiet">May control homeCore devices.</span>' : b.refused ? `<p class="err">It asked to run ${esc(b.refused)}, but may not control homeCore devices.</p>` : ''}
				${admin ? `<div class="row"><button class="hc-pill" data-do="change" data-id="${esc(b.id)}">Change</button><button class="hc-pill" data-do="allow" data-id="${esc(b.id)}">${b.allow_actions ? 'Stop it controlling devices' : 'Let it control devices'}</button><button class="hc-pill danger" data-do="remove" data-id="${esc(b.id)}">Remove</button></div>` : ''}
			</div>`;
		}).join('')}
	</div>
	${admin ? (this.#builderUrl ? `<div class="hc-card found">
		<div class="line"><span><b>From the Device Builder</b> <span class="hc-quiet">${esc(this.#builderUrl)}${this.#builderUser ? ` · signed in as ${esc(this.#builderUser)}` : ''}</span>${this.#builderOpen ? ' <span class="hc-tag bad" title="Anyone on your network can open it, read every board\'s key and your Wi-Fi password, and install firmware. Give it a password: see the notice.">No password</span>' : ''}</span>
			<span class="row"><button class="hc-pill" data-do="builder-refresh">Refresh</button><button class="hc-pill" data-do="builder-signin">${this.#builderUser ? 'Change sign-in' : 'Sign in'}</button><button class="hc-pill" data-do="builder-stop">Stop using it</button></span></div>
		${this.#builderErr ? `<p class="err">${esc(this.#builderErr)}</p>` : ''}
		${this.#builderSignIn ? `<div class="row hc-quiet">
			<input name="builder-user" placeholder="Username" aria-label="Device Builder username" autocomplete="off" value="${esc(this.#builderUser)}" style="${FIELD}">
			<input name="builder-pass" type="password" placeholder="${this.#builderUser ? 'Password (empty keeps it)' : 'Password'}" aria-label="Device Builder password" autocomplete="new-password" style="${FIELD}">
			<button class="hc-pill" data-do="builder-save">Save</button>
			<span>Empty username for a Device Builder without a password.</span></div>` : ''}
		${(this.#builderBoards ?? []).map((x, i) => `<div class="line">
			<span><b>${esc(x.name)}</b> <span class="hc-quiet">${esc(x.configuration)}${x.ip ? ` · ${esc(x.ip)}` : ''}${x.encrypted ? '' : ' · no encryption key set'}</span></span>
			${x.added ? '<span class="hc-tag good">Added</span>' : `<button class="hc-pill" data-do="builder-add" data-i="${i}" ${x.encrypted ? '' : 'disabled'}>Add</button>`}
		</div>`).join('')}
		${this.#builderBoards && !this.#builderBoards.length && !this.#builderErr ? '<p class="hc-quiet">No boards in the Device Builder yet.</p>' : ''}
	</div>` : `<div class="row hc-quiet"><input name="builder" placeholder="http://192.168.1.5:6052" aria-label="Device Builder address" value="${esc(this.#builderHere)}" style="${FIELD};min-width:240px">
		<input name="builder-user" placeholder="Username, if it has one" aria-label="Device Builder username" autocomplete="off" style="${FIELD}">
		<input name="builder-pass" type="password" placeholder="Password" aria-label="Device Builder password" autocomplete="new-password" style="${FIELD}">
		<button class="hc-pill" data-do="builder-use">Use ESPHome's Device Builder</button>
		<span>Add its boards without copying keys.</span></div>`) : ''}
	${admin ? `<label class="row hc-quiet"><button class="hc-pill" data-do="discovery">${this.#discovery ? 'Stop finding boards on the network' : 'Find boards on the network (mDNS)'}</button>
		<span>${this.#discovery ? 'On. Needs the plugin runtime on the host\'s network.' : 'Off. Boards are added by address.'}</span></label>` : ''}
</div>`;
	}
}

if (!customElements.get('hc-esphome-page')) customElements.define('hc-esphome-page', EspHomePage);
