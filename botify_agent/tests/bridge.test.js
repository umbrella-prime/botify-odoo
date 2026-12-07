import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { createContext, SourceTextModule, SyntheticModule } from 'node:vm';

const source = await readFile(new URL('../static/src/botify_service.js', import.meta.url), 'utf8');
const odooOrigin = 'https://odoo.test';
const frameOrigin = 'https://botify.test';
const identity = {
  assertion: 'o1.initial.signature',
  siteKey: 'wsk_odoo',
  frameUrl: `${frameOrigin}/widget/v1/frame?site=wsk_odoo`,
};
const envelope = (type, payload) => ({ botify: 1, type, payload });
const invoke = (name, args) => envelope('action.invoke', { callId: 'call_1', name, args });
const event = (name, data) => envelope('event', { name, data });
const execute = invoke('botify.odoo.execute', { grant: 'g1.payload.signature', refreshCsrf: true });

async function start(frameUrl = identity.frameUrl, { cookie = '', reduce = false } = {}) {
  const requests = [];
  /** Animation frames the bridge asked for, run by the test. */
  const frames = [];
  const replies = [];
  const actions = [];
  const children = [];
  const listeners = new Map();
  const frameWindow = {
    postMessage: (message, origin) => replies.push({ message: structuredClone(message), origin }),
  };
  function element(tag) {
    const classes = new Set();
    return {
      tag,
      style: {
        setProperty(name, value) {
          this[name] = value;
        },
      },
      contentWindow: tag === 'iframe' ? frameWindow : null,
      attributes: {},
      dataset: {},
      childNodes: [],
      get className() {
        return [...classes].join(' ');
      },
      set className(value) {
        classes.clear();
        for (const name of value.split(' ').filter(Boolean)) classes.add(name);
      },
      classList: {
        contains: (name) => classes.has(name),
        toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
        remove: (name) => classes.delete(name),
      },
      setAttribute(name, value) {
        this.attributes[name] = value;
      },
      replaceChildren(...nodes) {
        this.childNodes = nodes;
      },
      addEventListener() {},
      append(...nodes) {
        children.push(...nodes);
      },
      appendChild(node) {
        this.childNodes.push(node);
        children.push(node);
      },
      focus() {},
      getBoundingClientRect: () => ({ left: 1204, top: 724, width: 56, height: 56 }),
    };
  }
  const fetch = async (route, init) => {
    requests.push({
      route,
      csrf: init.headers['X-Botify-CSRF'],
      params: JSON.parse(init.body).params,
    });
    const result = {
      identity: {
        ...identity,
        frameUrl,
        assertion:
          requests.filter((request) => request.route.endsWith('/identity')).length === 1
            ? identity.assertion
            : 'o1.fresh.signature',
      },
      csrf: { csrfToken: 'refreshed-csrf' },
      pending: { events: ['n1.event.signature'] },
      ack: { acknowledged: 1 },
      execute: { ids: [42] },
    }[route.split('/').at(-1)];
    return {
      json: async () => ({
        result: {
          ok: true,
          result,
          ...(route.endsWith('/execute') ? { client: { action: { id: 42 } } } : {}),
        },
      }),
    };
  };
  const window = {
    location: new URL(odooOrigin),
    innerWidth: 1280,
    innerHeight: 800,
    matchMedia: (query) => ({ matches: reduce && query.includes('reduce') }),
    addEventListener: (type, handler) => listeners.set(type, handler),
  };
  const document = {
    head: element('head'),
    body: element('body'),
    documentElement: { lang: 'en-US' },
    cookie,
    createElement: element,
    createElementNS: (_namespace, tag) => element(tag),
  };
  const context = createContext({
    window,
    document,
    location: window.location,
    URL,
    TextEncoder,
    odoo: { csrf_token: 'page-csrf' },
  });
  const bus = new EventTarget();
  const busService = { subscribe() {}, start() {} };
  const hotkeys = [];
  const hotkey = { add: (key, callback, options) => hotkeys.push({ key, callback, options }) };
  const action = { doAction: (value) => actions.push(value) };
  const imports = {
    '@web/core/browser/browser': {
      browser: { fetch, setInterval() {}, requestAnimationFrame: (run) => frames.push(run) },
    },
    '@web/core/browser/router': { router: {}, routerBus: bus },
    '@web/core/registry': { registry: { category: () => ({ add() {} }) } },
    '@web/core/user': { user: { hasGroup: async () => true, activeCompanies: [{ id: 7 }] } },
    '@web/core/l10n/translation': { _t: (message) => message },
  };
  const addon = new SourceTextModule(source, { context });
  await addon.link((specifier) => {
    const entries = Object.entries(imports[specifier]);
    return new SyntheticModule(
      entries.map(([name]) => name),
      function () {
        for (const [name, value] of entries) this.setExport(name, value);
      },
      { context },
    );
  });
  await addon.evaluate();
  const service = await addon.namespace.botifyAgentService.start(
    { bus },
    {
      action,
      bus_service: busService,
      hotkey,
    },
  );
  const message = async (data, { origin = frameOrigin, source = frameWindow } = {}) => {
    await listeners.get('message')?.({ data, origin, source });
    await new Promise(setImmediate);
  };
  return {
    service,
    readLook: addon.namespace.readLook,
    dockWidth: addon.namespace.dockWidth,
    document,
    hotkeys,
    children,
    actions,
    requests,
    replies,
    message,
    action,
    bus,
    frames,
    listeners,
  };
}

test('mounts only a cross-origin frame and initializes it with the widget assertion and context', async () => {
  const { children, message, replies } = await start();
  assert.deepEqual(
    children.filter(({ tag }) => tag === 'script'),
    [],
  );
  const frame = children.find(({ tag }) => tag === 'iframe');
  assert.equal(frame?.src, identity.frameUrl);
  assert.match(frame.attributes.sandbox, /\ballow-downloads\b/);
  // The composer is a form (requestSubmit); without allow-forms the sandbox drops every message.
  assert.match(frame.attributes.sandbox, /\ballow-forms\b/);

  await message(envelope('ready', null), { origin: 'https://other.test' });
  await message(envelope('ready', null), { source: {} });
  assert.deepEqual(replies, []);
  await message(envelope('ready', null));
  assert.deepEqual(replies, [
    {
      origin: frameOrigin,
      message: envelope('init', {
        siteKey: 'wsk_odoo',
        locale: 'en',
        identity: { assertion: identity.assertion },
        context: {
          odoo: {
            model: null,
            id: null,
            action: null,
            activeCompanies: [{ id: 7, name: undefined }],
          },
        },
        actions: [],
        open: false,
        host: { scheme: 'light', dock: true },
      }),
    },
    { origin: frameOrigin, message: envelope('layout', { docked: false }) },
    { origin: frameOrigin, message: envelope('notifications', { events: ['n1.event.signature'] }) },
  ]);
});

test('refuses a same-origin or non-HTTP(S) frame URL', async () => {
  for (const url of [`${odooOrigin}/widget/v1/frame`, 'javascript:void(0)']) {
    const { children, service } = await start(url);
    assert.equal(service.available, false);
    assert.deepEqual(children, []);
  }
});

test('drops wrong senders, unknown messages and arguments outside the allow-list', async () => {
  const { message, requests, replies, actions } = await start();
  await message(execute);
  assert.equal(requests.length, 1);
  await message(envelope('ready', null));
  const requestCount = requests.length;
  const replyCount = replies.length;
  await message(execute, { origin: 'https://other.test' });
  await message(execute, { source: {} });
  for (const data of [
    envelope('rpc', { route: '/web/dataset/call_kw' }),
    event('csrf', {}),
    event('identity.expired', { includeSession: true }),
    event('identity.expired', new Date()),
    event('notifications.acked', new Array(1)),
    event('notifications.acked', { acks: [null] }),
    event('notifications.acked', { acks: new Array(1) }),
    event('notifications.acked', { acks: Array(21).fill('a1.receipt.signature') }),
    invoke('website.action', {}),
    invoke('botify.odoo.execute', { grant: 'g1.payload.signature', context: {} }),
    invoke('botify.odoo.execute', { grant: 'g1.payload.signature', refreshCsrf: 'true' }),
    invoke('botify.odoo.execute', { grant: 'invalid' }),
    { ...execute, route: '/web/dataset/call_kw' },
    { ...execute, botify: 2 },
    envelope('state', { open: 'false' }),
    envelope('unread', { count: -1 }),
  ]) {
    await message(data);
  }
  assert.equal(requests.length, requestCount);
  assert.equal(replies.length, replyCount);
  assert.deepEqual(actions, []);
});

test('relays refresh, grants, acknowledgments and toggle with host-owned credentials', async () => {
  const { service, message, requests, replies, actions, action, bus } = await start();
  await message(envelope('ready', null));
  service.toggle();
  assert.deepEqual(replies.at(-1), { origin: frameOrigin, message: envelope('open', null) });
  await message(envelope('state', { open: false }));
  service.toggle();
  assert.deepEqual(replies.at(-1), { origin: frameOrigin, message: envelope('open', null) });

  action.currentController = { state: { model: 'crm.lead', resId: 42 } };
  bus.dispatchEvent(new Event('ACTION_MANAGER:UI-UPDATED'));
  assert.equal(replies.at(-1).message.type, 'context');
  assert.equal(replies.at(-1).message.payload.odoo.model, 'crm.lead');
  assert.equal(replies.at(-1).message.payload.odoo.id, 42);

  await message(event('identity.expired', {}));
  assert.deepEqual(replies.at(-1), {
    origin: frameOrigin,
    message: envelope('identify', { assertion: 'o1.fresh.signature' }),
  });
  await message(execute);
  assert.deepEqual(requests.slice(-2), [
    { route: '/botify_agent/v1/csrf', csrf: 'page-csrf', params: {} },
    {
      route: '/botify_agent/v1/execute',
      csrf: 'refreshed-csrf',
      params: { grant_token: 'g1.payload.signature', context: { allowed_company_ids: [7] } },
    },
  ]);
  assert.deepEqual(actions, [{ id: 42 }]);
  assert.deepEqual(replies.at(-1), {
    origin: frameOrigin,
    message: envelope('action.result', {
      callId: 'call_1',
      ok: true,
      result: { ok: true, result: { ids: [42] } },
    }),
  });

  await message(event('notifications.acked', { acks: ['a1.receipt.signature'] }));
  assert.deepEqual(requests.at(-1), {
    route: '/botify_agent/v1/events/ack',
    csrf: 'refreshed-csrf',
    params: { acks: ['a1.receipt.signature'] },
  });
  assert.doesNotMatch(JSON.stringify(replies), /csrf|client/);
});

/** The launcher as drawn: host side and variables, classes, glyph path and label text. */
function drawn(children) {
  const host = children.find(({ attributes }) => 'data-botify-widget' in attributes);
  const launcher = children.find(({ className }) => className.split(' ').includes('launcher'));
  const [glyph, ...rest] = launcher.childNodes;
  const label = rest.find(({ className }) => className === 'text');
  return {
    host: host.className,
    vars: Object.fromEntries(Object.entries(host.style).filter(([name]) => name.startsWith('--'))),
    launcher: launcher.className,
    glyph: glyph.childNodes[0].attributes.d,
    label: label ? label.textContent : null,
    innerHTML: launcher.innerHTML ?? label?.innerHTML,
  };
}

const CHAT = 'M4 4h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H8l-4 4V6a2 2 0 0 1 2-2z';
const DEFAULT_VARS = {
  '--bw-primary': '#4f46e5',
  '--bw-on-primary': '#ffffff',
  '--bw-ring': '#4f46e566',
  '--bw-glow': '#4f46e555',
  '--bw-radius': '16px',
  '--bw-size': '56px',
  '--bw-ox': '20px',
  '--bw-oy': '20px',
  '--bw-width': '380px',
  '--bw-dock': '420px',
};

test('draws the website default launcher until the frame sends a look', async () => {
  const { children, message } = await start();
  const before = drawn(children);
  assert.deepEqual(before, {
    host: 'o_botify_widget o_botify_right',
    vars: DEFAULT_VARS,
    launcher: 'launcher movable enter',
    glyph: CHAT,
    label: null,
    innerHTML: undefined,
  });
  const studio = { primary: '#0F766E', position: 'left', style: 'label', label: 'اسألني' };
  // Before the frame is ready, or from anyone but the frame: ignored.
  await message(envelope('look', studio));
  await message(envelope('ready', null));
  await message(envelope('look', studio), { origin: 'https://other.test' });
  await message(envelope('look', studio), { source: {} });
  assert.deepEqual(drawn(children), before);
});

test('follows the widget studio look the frame sends', async () => {
  const { children, message, service } = await start();
  await message(envelope('ready', null));
  await message(
    envelope('look', {
      primary: '#0F766E',
      radius: 8,
      position: 'left',
      width: 'wide',
      style: 'label',
      icon: 'headset',
      label: 'اسألني',
      size: 'lg',
      offsetX: 24,
      offsetY: 24,
      hideOnMobile: true,
      animation: 'pulse',
    }),
  );
  const look = drawn(children);
  assert.equal(look.host, 'o_botify_widget o_botify_left');
  assert.deepEqual(look.vars, {
    '--bw-primary': '#0F766E',
    '--bw-on-primary': '#ffffff',
    '--bw-ring': '#0F766E66',
    '--bw-glow': '#0F766E55',
    '--bw-radius': '8px',
    '--bw-size': '64px',
    '--bw-ox': '24px',
    '--bw-oy': '24px',
    '--bw-width': '440px',
    '--bw-dock': '420px',
  });
  assert.equal(look.launcher, 'launcher pill no-mobile movable enter pulse');
  assert.equal(look.label, 'اسألني');
  // Open: the close glyph, no label, the panel shown (on the launcher's side, by host class).
  service.toggle();
  const frame = children.find(({ tag }) => tag === 'iframe');
  assert.equal(frame.classList.contains('open'), true);
  assert.equal(drawn(children).label, null);
  assert.notEqual(drawn(children).glyph, look.glyph);
});

test('ignores or clamps a hostile look and never injects markup', async () => {
  const { children, message, readLook } = await start();
  await message(envelope('ready', null));
  const hostile = {
    primary: 'red;background:url(x)',
    radius: -5,
    position: 'top',
    width: 'full',
    style: 'avatar',
    icon: '<svg onload=alert(1)>',
    label: '  <img src=x onerror=alert(1)><script>alert(1)</script>  ',
    size: 9999,
    offsetX: 9999,
    offsetY: Number.NaN,
    hideOnMobile: 'yes',
    animation: 'spin',
    avatarUrl: 'https://evil.test/x.png',
  };
  await message(envelope('look', hostile));
  const look = drawn(children);
  assert.equal(look.host, 'o_botify_widget o_botify_right');
  assert.deepEqual(look.vars, { ...DEFAULT_VARS, '--bw-radius': '0px', '--bw-ox': '120px' });
  // An avatar from any origin but the Botify frame's is drawn as the icon: Odoo fetches nothing else.
  assert.equal(look.launcher, 'launcher movable enter');
  assert.equal(look.glyph, CHAT);
  assert.equal(look.innerHTML, undefined);
  assert.doesNotMatch(JSON.stringify(look.vars), /url|;|evil/);

  // A label is only ever text: kept verbatim (trimmed) in textContent.
  await message(envelope('look', { style: 'label', label: hostile.label }));
  assert.equal(drawn(children).label, '<img src=x onerror=alert(1)><script>alert(1)</script>');
  assert.equal(drawn(children).innerHTML, undefined);
  assert.equal(readLook({ label: 'x'.repeat(500) }).label.length, 60);

  const inherited = Object.create({ primary: '#000000', position: 'left' });
  for (const payload of [null, 'look', ['#0F766E'], 42, new Date(), inherited]) {
    assert.deepEqual({ ...readLook(payload) }, { ...readLook({}) });
  }
  // A malformed look goes back to the default rather than keeping the previous one.
  await message(envelope('look', { primary: '#0F766E', position: 'left' }));
  await message(envelope('look', 'nonsense'));
  assert.equal(drawn(children).host, 'o_botify_widget o_botify_right');
  assert.equal(drawn(children).vars['--bw-primary'], '#4f46e5');
});

test('draws the avatar only from the Botify frame origin, and the online dot', async () => {
  const { children, message } = await start();
  await message(envelope('ready', null));
  await message(
    envelope('look', {
      style: 'avatar',
      avatarUrl: `${frameOrigin}/widget/v1/sites/x/avatar`,
      online: true,
    }),
  );
  const launcher = children.find(({ className }) => className.split(' ').includes('launcher'));
  assert.equal(launcher.childNodes[0].tag, 'img');
  assert.equal(launcher.childNodes[0].src, `${frameOrigin}/widget/v1/sites/x/avatar`);
  assert.equal(launcher.classList.contains('picture'), true);
  assert.equal(
    launcher.childNodes.some(({ className }) => className === 'dot'),
    true,
  );
  await message(
    envelope('look', {
      style: 'avatar',
      avatarUrl: `${frameOrigin}/widget/v1/sites/x/avatar`,
      avatar: { kind: 'image', frame: 'rounded' },
    }),
  );
  assert.equal(launcher.childNodes[0].className, 'face rounded');
  await message(envelope('look', { style: 'avatar', avatarUrl: 'https://evil.test/a.png' }));
  assert.equal(launcher.childNodes[0].tag, 'svg');
});

test('draws the agent persona the frame computed, and falls back to the icon', async () => {
  const { children, message, readLook } = await start();
  await message(envelope('ready', null));
  const persona = {
    kind: 'agent',
    color: '#1F6F5C',
    eye: '#F4F1EA',
    outline: 'M150 0Q150 9 149 18.5Q-3 1.2 150 0Z',
  };
  await message(envelope('look', { style: 'avatar', avatar: persona }));
  const launcher = children.find(({ className }) => className.split(' ').includes('launcher'));
  const [face] = launcher.childNodes;
  assert.equal(face.tag, 'svg');
  assert.equal(face.attributes.class, 'agent');
  assert.equal(face.attributes.viewBox, '-170 -170 340 340');
  const [lean] = face.childNodes;
  assert.equal(lean.attributes.class, 'agent-body');
  const [body, eyeGroup] = lean.childNodes;
  assert.deepEqual(body.attributes, { d: persona.outline, fill: '#1F6F5C' });
  assert.equal(eyeGroup.attributes.class, 'agent-eyes');
  assert.deepEqual(
    eyeGroup.childNodes.map(({ attributes }) => [attributes.class, attributes.fill]),
    [
      ['agent-eye', '#F4F1EA'],
      ['agent-eye', '#F4F1EA'],
    ],
  );
  assert.equal(launcher.classList.contains('picture'), true);
  // Only for avatar launchers.
  await message(envelope('look', { style: 'icon', avatar: persona }));
  assert.equal(drawn(children).glyph, CHAT);
  assert.equal(launcher.classList.contains('picture'), false);
  // No persona and no picture: the icon.
  await message(envelope('look', { style: 'avatar' }));
  assert.equal(drawn(children).glyph, CHAT);

  // Anything that is not a plain outline and two colours is dropped.
  for (const avatar of [
    { ...persona, outline: 'M0 0Q1 1 2 2Z" onload="alert(1)' },
    { ...persona, outline: `M0 0${'Q1 1 2 2'.repeat(3000)}Z` },
    { ...persona, color: 'red' },
    { ...persona, eye: 'url(#x)' },
    { kind: 'image', frame: 'star' },
    { kind: 'svg', outline: persona.outline },
    'agent',
  ]) {
    assert.equal(readLook({ style: 'avatar', avatar }).avatar, null);
  }
  assert.deepEqual(
    { ...readLook({ avatar: { kind: 'image', frame: 'rounded', extra: 1 } }).avatar },
    {
      kind: 'image',
      frame: 'rounded',
    },
  );
});

test('the drawn face follows the pointer, hides while open and comes back happy', async () => {
  const persona = { kind: 'agent', color: '#1F6F5C', eye: '#F4F1EA', outline: 'M1 0Q0 1 1 0Z' };
  const { children, message, service, frames, listeners } = await start();
  await message(envelope('ready', null));
  await message(envelope('look', { style: 'avatar', avatar: persona }));
  const host = children.find(({ attributes }) => 'data-botify-widget' in attributes);
  const launcher = children.find(({ className }) => className.split(' ').includes('launcher'));
  const parts = () => {
    const [lean] = launcher.childNodes[0].childNodes;
    return { lean, eyes: lean.childNodes[1] };
  };
  assert.equal(launcher.className, 'launcher movable enter picture live');
  assert.equal(host.classList.contains('o_botify_face'), true);

  // The pointer far up and to the left of the face (bottom-right): it looks and leans there.
  const pointer = listeners.get('pointermove');
  pointer({ clientX: 0, clientY: 0 });
  pointer({ clientX: 10, clientY: 10 });
  assert.equal(frames.length, 1, 'one frame per animation frame, however many moves');
  frames.shift()();
  assert.equal(parts().eyes.style.transform, 'translate(-22px, -15px)');
  assert.equal(parts().lean.style.transform, 'translate(-9px, -4px) rotate(-6deg)');

  // Open: the face stays (hidden by CSS, out of the tab order); the panel grows from it.
  service.toggle();
  assert.equal(launcher.childNodes[0].attributes.class, 'agent');
  assert.equal(launcher.classList.contains('open'), true);
  assert.equal(launcher.classList.contains('live'), true);
  assert.equal(launcher.inert, true);
  // Closed: it springs back.
  service.toggle();
  assert.equal(launcher.classList.contains('back'), true);
  assert.equal(launcher.inert, false);

  // `motion: none` and pictures stay still.
  await message(envelope('look', { style: 'avatar', avatar: persona, motion: 'none' }));
  assert.equal(launcher.classList.contains('live'), false);
  pointer({ clientX: 0, clientY: 0 });
  assert.equal(frames.length, 0);
  await message(
    envelope('look', { style: 'avatar', avatarUrl: `${frameOrigin}/widget/v1/sites/x/avatar` }),
  );
  assert.equal(launcher.className, 'launcher movable enter picture back');
  // An icon launcher keeps the round button and its close glyph.
  await message(envelope('look', { style: 'icon' }));
  assert.equal(host.classList.contains('o_botify_face'), false);
  service.toggle();
  assert.equal(launcher.classList.contains('back'), false);
  assert.equal(launcher.inert, false);
});

test('a face stays still when the employee asks for reduced motion', async () => {
  const persona = { kind: 'agent', color: '#1F6F5C', eye: '#F4F1EA', outline: 'M1 0Q0 1 1 0Z' };
  const { children, message, frames, listeners } = await start(identity.frameUrl, { reduce: true });
  await message(envelope('ready', null));
  await message(envelope('look', { style: 'avatar', avatar: persona }));
  const launcher = children.find(({ className }) => className.split(' ').includes('launcher'));
  assert.equal(launcher.classList.contains('live'), false);
  listeners.get('pointermove')({ clientX: 0, clientY: 0 });
  assert.equal(frames.length, 0);
});

test('reads every launcher and behaviour setting, and clamps them', async () => {
  const { readLook } = await start();
  const look = readLook({
    draggable: false,
    teaser: '  Need a hand?  ',
    autoOpenSeconds: 999,
    online: true,
    mode: 'dark',
    title: 'Sara',
    avatarUrl: 'javascript:alert(1)',
  });
  assert.equal(look.draggable, false);
  assert.equal(look.teaser, 'Need a hand?');
  assert.equal(look.autoOpenSeconds, 120);
  assert.equal(look.online, true);
  assert.equal(look.mode, 'dark');
  assert.equal(look.title, 'Sara');
  assert.equal(look.avatarUrl, null);
  assert.equal(readLook({ mode: 'neon' }).mode, 'auto');
  assert.equal(readLook({}).motion, 'full');
  assert.equal(readLook({ motion: 'calm' }).motion, 'calm');
  assert.equal(readLook({ motion: 'wild' }).motion, 'full');
});

test("an auto look follows Odoo's dark mode", async () => {
  const { children, message, replies } = await start(identity.frameUrl, {
    cookie: 'frontend_lang=en_US; color_scheme=dark',
  });
  await message(envelope('ready', null));
  assert.deepEqual(replies[0].message.payload.host, { scheme: 'dark', dock: true });
  const host = children.find(({ attributes }) => 'data-botify-widget' in attributes);
  await message(envelope('look', { mode: 'auto' }));
  assert.equal(host.classList.contains('o_botify_dark'), true);
  await message(envelope('look', { mode: 'light' }));
  assert.equal(host.classList.contains('o_botify_dark'), false);
});

test('docks the panel beside Odoo when the frame asks, and tells the frame', async () => {
  const { children, document, message, replies, service, dockWidth } = await start();
  await message(envelope('ready', null));
  const host = children.find(({ attributes }) => 'data-botify-widget' in attributes);
  await message(envelope('layout', { docked: 'yes' }));
  await message(envelope('layout', { docked: true, extra: 1 }));
  assert.equal(host.classList.contains('o_botify_docked'), false);
  await message(envelope('layout', { docked: true }));
  assert.equal(host.classList.contains('o_botify_docked'), true);
  assert.deepEqual(replies.at(-1).message, envelope('layout', { docked: true }));
  // Odoo's content makes room only while the docked chat is open.
  assert.equal(document.body.classList.contains('o_botify_docked_body'), false);
  service.toggle();
  assert.equal(document.body.classList.contains('o_botify_docked_body'), true);
  service.toggle();
  assert.equal(document.body.classList.contains('o_botify_docked_body'), false);
  assert.equal(dockWidth(10, 1600), 320);
  assert.equal(dockWidth(5000, 1600), 1120);
  assert.equal(dockWidth(Number.NaN, 1600), 420);
});

test('sends the selected list records with the page, only for that model', async () => {
  const { bus, message, replies } = await start();
  await message(envelope('ready', null));
  const select = (detail) => bus.dispatchEvent(new CustomEvent('BOTIFY:SELECTION', { detail }));
  select({ model: null, ids: [1] });
  select({ model: 'sale.order', ids: [3, 4, -1, 'x'] });
  // The page is not on sale.order (the router stub has no model): nothing selected is claimed.
  assert.equal(replies.at(-1).message.type, 'context');
  assert.equal(replies.at(-1).message.payload.odoo.selectedIds, undefined);
});

test('opens and closes from anywhere with Alt+Shift+B', async () => {
  const { children, hotkeys } = await start();
  assert.equal(hotkeys.length, 1);
  assert.equal(hotkeys[0].key, 'alt+shift+b');
  assert.deepEqual({ ...hotkeys[0].options }, { global: true, bypassEditableProtection: true });
  const frame = children.find(({ tag }) => tag === 'iframe');
  hotkeys[0].callback();
  assert.equal(frame.classList.contains('open'), true);
});
