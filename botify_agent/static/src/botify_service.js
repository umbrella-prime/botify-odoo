import { browser } from '@web/core/browser/browser';
import { router, routerBus } from '@web/core/browser/router';
import { _t } from '@web/core/l10n/translation';
import { registry } from '@web/core/registry';
import { user } from '@web/core/user';

/**
 * Loads the Botify assistant for employees in the "Botify Agent user" group
 * and relays the operations Botify grants to this module's `execute` route.
 * The browser relay is a capability transport, not an authorization bypass:
 * every operation carries a grant bound to this Odoo session and runs with
 * the employee's own Odoo rights.
 */

const IDENTITY = '/botify_agent/v1/identity';
const EXECUTE = '/botify_agent/v1/execute';
const CSRF = '/botify_agent/v1/csrf';
const PENDING = '/botify_agent/v1/events/pending';
const ACK = '/botify_agent/v1/events/ack';
const PROTOCOL_VERSION = 1;
const EXECUTE_ACTION = 'botify.odoo.execute';
/** Events Botify has not acknowledged are leased for 60 s, then handed out again. */
const RETRY_MS = 3 * 60 * 1000;

/** A token fetched from the server after the page's own went stale; null until needed. */
let freshCsrfToken = null;

function hasKeys(value, required, optional = []) {
  return (
    Object.prototype.toString.call(value) === '[object Object]' &&
    required.every((key) => Object.hasOwn(value, key)) &&
    Object.keys(value).every((key) => required.includes(key) || optional.includes(key))
  );
}

function isToken(value, pattern, maxLength) {
  return typeof value === 'string' && value.length <= maxLength && pattern.test(value);
}

function isGrantRequest(payload) {
  return (
    hasKeys(payload, ['callId', 'name', 'args']) &&
    typeof payload.callId === 'string' &&
    payload.callId.length > 0 &&
    payload.callId.length <= 192 &&
    payload.name === EXECUTE_ACTION &&
    hasKeys(payload.args, ['grant'], ['refreshCsrf']) &&
    isToken(payload.args.grant, /^g1\.[\w-]+\.[\w-]+$/, 48000) &&
    (!Object.hasOwn(payload.args, 'refreshCsrf') || typeof payload.args.refreshCsrf === 'boolean')
  );
}

function isAck(data) {
  return (
    hasKeys(data, ['acks']) &&
    Array.isArray(data.acks) &&
    data.acks.length > 0 &&
    data.acks.length <= 20 &&
    [...data.acks].every((token) => isToken(token, /^a1\.[\w-]+\.[\w-]+$/, 2048))
  );
}

/**
 * The launcher's look. The Botify frame sends the installation's widget studio
 * settings in a `look` message (at load, and again after a studio save); only
 * these keys are read, each validated, and anything else keeps the default
 * (the website widget's default look).
 */
const DEFAULT_LOOK = Object.freeze({
  primary: '#4f46e5',
  radius: 16,
  position: 'right',
  width: 'regular',
  style: 'icon',
  icon: 'chat',
  label: '',
  size: 'md',
  offsetX: 20,
  offsetY: 20,
  hideOnMobile: false,
  animation: 'none',
  draggable: true,
  teaser: '',
  autoOpenSeconds: 0,
  online: false,
  mode: 'auto',
  title: '',
  avatarUrl: null,
  /** The persona the frame computed (`HostLauncherAvatar` in the widget's `protocol.ts`), or none. */
  avatar: null,
  /** `none` keeps the drawn face still; a frame that does not send it means full. */
  motion: 'full',
});
const LOOK_ENUMS = {
  position: ['right', 'left'],
  width: ['compact', 'regular', 'wide'],
  style: ['icon', 'label', 'avatar'],
  icon: ['chat', 'sparkle', 'help', 'headset'],
  size: ['sm', 'md', 'lg'],
  animation: ['none', 'pulse', 'bounce'],
  mode: ['light', 'dark', 'auto'],
  motion: ['full', 'calm', 'none'],
};
/** The domain schema's ranges (`WidgetThemeSchema`, `WidgetLauncherSchema`, `WidgetBehaviorSchema`). */
const LOOK_RANGES = {
  radius: [0, 24],
  offsetX: [0, 120],
  offsetY: [0, 120],
  autoOpenSeconds: [0, 120],
};
const LOOK_TEXTS = { label: 60, teaser: 80, title: 60 };
const LOOK_FLAGS = ['hideOnMobile', 'draggable', 'online'];
/** The website launcher's sizes (`loader.ts`). */
const LAUNCHER_PX = { sm: 48, md: 56, lg: 64 };
const PANEL_PX = { compact: 340, regular: 380, wide: 440 };
const DOCK_MIN = 320;
const DOCK_DEFAULT = 420;
/** A press that travels less than this is a click, not a drag (`loader.ts`). */
const DRAG_THRESHOLD_PX = 6;
const EDGE_PX = 8;
/** Opens and closes the chat from anywhere in Odoo. */
const SHORTCUT = 'alt+shift+b';
/** The selection a list may report: enough for "the selected records", within the 4 KB context. */
const MAX_SELECTED = 200;
const HEX_COLOR = /^#[0-9a-fA-F]{6}$/;
/** The agent's outline: only moves and curves through numbers, so it can only ever be a shape. */
const AGENT_OUTLINE = /^M[-\d. ]+(?:Q[-\d. ]+)+Z$/;
const AGENT_OUTLINE_CHARS = 16000;
/** Launcher glyphs (24×24, filled), as on the website. */
const ICONS = {
  chat: 'M4 4h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H8l-4 4V6a2 2 0 0 1 2-2z',
  sparkle:
    'M11 2.5l2.2 6.3 6.3 2.2-6.3 2.2L11 19.5l-2.2-6.3L2.5 11l6.3-2.2zM18.5 15l1 2.5 2.5 1-2.5 1-1 2.5-1-2.5-2.5-1 2.5-1z',
  help: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 17h-2v-2h2v2zm2.07-7.75-.9.92C13.45 12.9 13 13.5 13 15h-2v-.5c0-1.1.45-2.1 1.17-2.83l1.24-1.26A2 2 0 0 0 14 9a2 2 0 0 0-4 0H8a4 4 0 0 1 8 0c0 .88-.36 1.68-.93 2.25z',
  headset:
    'M12 1a9 9 0 0 0-9 9v7a3 3 0 0 0 3 3h3v-8H5v-2a7 7 0 0 1 14 0v2h-4v8h4v1h-7v2h6a3 3 0 0 0 3-3V10a9 9 0 0 0-9-9z',
};
const CLOSE_ICON =
  'M6.4 5 12 10.6 17.6 5 19 6.4 13.4 12 19 17.6 17.6 19 12 13.4 6.4 19 5 17.6 10.6 12 5 6.4z';

/** The persona the frame computed: a plain outline and two colours, or a picture frame; else none. */
function readAvatar(face) {
  if (Object.prototype.toString.call(face) !== '[object Object]') return null;
  const { kind, color, eye, outline, frame } = face;
  if (
    kind === 'agent' &&
    HEX_COLOR.test(color) &&
    HEX_COLOR.test(eye) &&
    typeof outline === 'string' &&
    outline.length <= AGENT_OUTLINE_CHARS &&
    AGENT_OUTLINE.test(outline)
  ) {
    return { kind, color, eye, outline };
  }
  if (kind === 'image' && (frame === 'circle' || frame === 'rounded')) return { kind, frame };
  return null;
}

/** A look from untrusted input: valid fields are kept, numbers clamped, the rest default. */
export function readLook(value) {
  const look = { ...DEFAULT_LOOK };
  if (Object.prototype.toString.call(value) !== '[object Object]') return look;
  const field = (key) => (Object.hasOwn(value, key) ? value[key] : undefined);
  if (typeof field('primary') === 'string' && HEX_COLOR.test(field('primary'))) {
    look.primary = field('primary');
  }
  for (const [key, allowed] of Object.entries(LOOK_ENUMS)) {
    if (allowed.includes(field(key))) look[key] = field(key);
  }
  for (const [key, [min, max]] of Object.entries(LOOK_RANGES)) {
    const number = field(key);
    if (typeof number === 'number' && Number.isFinite(number)) {
      look[key] = Math.min(max, Math.max(min, Math.round(number)));
    }
  }
  for (const key of LOOK_FLAGS) {
    if (typeof field(key) === 'boolean') look[key] = field(key);
  }
  for (const [key, max] of Object.entries(LOOK_TEXTS)) {
    if (typeof field(key) === 'string') look[key] = field(key).trim().slice(0, max);
  }
  // Only an http(s) picture without characters that could leave a URL; the origin is checked on use.
  const avatar = field('avatarUrl');
  if (
    typeof avatar === 'string' &&
    avatar.length <= 2048 &&
    /^https?:\/\/[^\s"'()<>\\]+$/.test(avatar)
  ) {
    look.avatarUrl = avatar;
  }
  look.avatar = readAvatar(field('avatar'));
  return look;
}

/** Odoo's own colour scheme: its dark mode is the `color_scheme` cookie. */
function odooScheme() {
  return /(?:^|;\s*)color_scheme=dark(?:;|$)/.test(document.cookie || '') ? 'dark' : 'light';
}

/** Storage that may be blocked: reads fall back, writes are best effort. */
function stored(storage, key, fallback) {
  try {
    const value = JSON.parse(storage?.getItem(key) ?? 'null');
    return value ?? fallback;
  } catch {
    return fallback;
  }
}
function store(storage, key, value) {
  try {
    storage?.setItem(key, JSON.stringify(value));
  } catch {
    // Storage blocked: lasts for this page view.
  }
}

/** A dragged launcher's spot: the screen side it settled on and its height above the bottom. */
export function readSpot(value) {
  if (Object.prototype.toString.call(value) !== '[object Object]') return null;
  const { side, y } = value;
  if ((side !== 'left' && side !== 'right') || typeof y !== 'number' || !Number.isFinite(y)) {
    return null;
  }
  return { side, y: Math.max(0, Math.round(y)) };
}

/** The docked panel's width: kept between a usable chat and most of the screen. */
function dockMax(viewport) {
  return Math.max(DOCK_MIN, Math.round(viewport * 0.7));
}
export function dockWidth(value, viewport) {
  const max = dockMax(viewport);
  const width =
    typeof value === 'number' && Number.isFinite(value) ? Math.round(value) : DOCK_DEFAULT;
  return Math.min(max, Math.max(DOCK_MIN, width));
}

/** Text on the primary colour: white while it keeps a 3:1 contrast, else dark ink (`look.ts`). */
function onColor(hex) {
  const channel = (start) => {
    const value = Number.parseInt(hex.slice(start, start + 2), 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  const luminance = 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5);
  return 1.05 / (luminance + 0.05) >= 3 ? '#ffffff' : '#111318';
}

const SVG_NS = 'http://www.w3.org/2000/svg';

function icon(path) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const shape = document.createElementNS(SVG_NS, 'path');
  shape.setAttribute('d', path);
  svg.appendChild(shape);
  return svg;
}

/**
 * The drawn agent, as the website draws it (`agent-face.ts`): its body and two blinking eyes,
 * in groups the launcher leans (`agent-body`) and turns toward the pointer (`agent-eyes`).
 */
function agentFace({ color, eye, outline }) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '-170 -170 340 340');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'agent');
  const group = (parent, name) => {
    const g = document.createElementNS(SVG_NS, 'g');
    g.setAttribute('class', name);
    parent.appendChild(g);
    return g;
  };
  const lean = group(svg, 'agent-body');
  const body = document.createElementNS(SVG_NS, 'path');
  body.setAttribute('d', outline);
  body.setAttribute('fill', color);
  lean.appendChild(body);
  const eyes = group(lean, 'agent-eyes');
  for (const x of [-53, 27]) {
    const rect = document.createElementNS(SVG_NS, 'rect');
    const attributes = { class: 'agent-eye', x, y: -49, width: 26, height: 62, rx: 13, fill: eye };
    for (const [name, value] of Object.entries(attributes)) rect.setAttribute(name, String(value));
    eyes.appendChild(rect);
  }
  return { svg, lean, eyes };
}

/** The visitor asked the system for less motion. */
function reducedMotion() {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true;
}

function widgetFrameUrl(value) {
  if (typeof value !== 'string') return null;
  try {
    const url = new URL(value);
    if (
      (url.protocol === 'https:' || url.protocol === 'http:') &&
      url.origin !== window.location.origin &&
      !url.username &&
      !url.password
    ) {
      return url;
    }
  } catch {
    // Invalid installation URL.
  }
  return null;
}

/** JSON-RPC to this module, with the explicit CSRF header its routes require. */
async function call(route, params) {
  try {
    const response = await browser.fetch(route, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-Botify-CSRF': freshCsrfToken ?? odoo.csrf_token,
      },
      body: JSON.stringify({ jsonrpc: '2.0', method: 'call', id: Date.now(), params }),
    });
    const body = await response.json();
    if (body.error) {
      const expired = /SessionExpired/.test(body.error.data?.name || '');
      return {
        ok: false,
        error: {
          code: expired ? 'AUTH_EXPIRED' : 'INTERNAL',
          message: expired ? _t('the Odoo session expired') : _t('Odoo could not answer'),
        },
      };
    }
    return body.result;
  } catch {
    return { ok: false, error: { code: 'INTERNAL', message: _t('Odoo could not be reached') } };
  }
}

/** Re-reads this session's CSRF token from the server (the page's copy can go stale). */
async function refreshCsrfToken() {
  const answer = await call(CSRF, {});
  if (answer?.ok && typeof answer.result?.csrfToken === 'string') {
    freshCsrfToken = answer.result.csrfToken;
  }
}

/**
 * Where the employee is right now. Prefer the action service's current
 * controller: menu clicks update it immediately and only then push the
 * router (debounced, and without a ROUTE_CHANGE). The router alone is for
 * back/forward and in-app `<a href>` navigations.
 */
function pageContext(actionService, selection) {
  const route = router.current || {};
  const controller = actionService.currentController;
  const ctrl = controller?.state || {};
  const act = controller?.action || {};
  const model = ctrl.model || route.model || act.res_model || null;
  const id = ctrl.resId ?? route.resId ?? null;
  const actionKey = ctrl.action || route.action || act.tag || act.path || act.id || null;
  const name = controller?.displayName || act.display_name || act.name || null;
  const view = controller?.props?.type || route.view_type || null;
  const activeCompanies = user.activeCompanies.map(({ id, name }) => ({
    id,
    name: typeof name === 'string' ? name.slice(0, 80) : undefined,
  }));
  const context = {
    odoo: {
      model: model || null,
      id: id ?? null,
      action: actionKey ?? null,
      ...(name ? { name: String(name).slice(0, 120) } : {}),
      ...(view ? { view: String(view).slice(0, 32) } : {}),
      // Records ticked in this list (the list reports them; another screen's never count).
      ...(selection?.model === model && selection.ids.length > 0 && !id
        ? { selectedIds: selection.ids.slice(0, MAX_SELECTED) }
        : {}),
      activeCompanies,
    },
  };
  const size = () => new TextEncoder().encode(JSON.stringify(context)).length;
  // Keep the companies' IDs, then fewer selected IDs, within the widget's 4 KB context limit.
  if (size() > 4096) context.odoo.activeCompanies = activeCompanies.map(({ id }) => ({ id }));
  if (size() > 4096 && context.odoo.selectedIds) {
    context.odoo.selectedIds = context.odoo.selectedIds.slice(0, 20);
  }
  return context;
}

export const botifyAgentService = {
  dependencies: ['action', 'bus_service', 'hotkey'],
  async start(env, { action, bus_service, hotkey }) {
    const unavailable = { available: false, toggle() {} };
    if (!(await user.hasGroup('botify_agent.group_botify_user'))) {
      return unavailable;
    }
    const first = await call(IDENTITY, {});
    if (!first?.ok || !first.result) {
      return unavailable;
    }
    const { frameUrl, siteKey } = first.result;
    const url = widgetFrameUrl(frameUrl);
    if (!url || typeof siteKey !== 'string' || typeof first.result.assertion !== 'string') {
      return unavailable;
    }

    const host = document.createElement('div');
    host.setAttribute('data-botify-widget', '');
    host.className = 'o_botify_widget';
    const frame = document.createElement('iframe');
    frame.id = 'o_botify_chat';
    frame.title = _t('Botify chat');
    frame.className = 'o_botify_panel';
    frame.setAttribute(
      'sandbox',
      'allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads',
    );
    frame.setAttribute('allow', 'clipboard-write');
    frame.setAttribute('referrerpolicy', 'no-referrer');

    const launcher = document.createElement('button');
    launcher.type = 'button';
    launcher.setAttribute('aria-controls', frame.id);
    launcher.setAttribute('aria-keyshortcuts', 'Alt+Shift+B');
    const badge = document.createElement('span');
    badge.className = 'badge';
    badge.hidden = true;
    const dot = document.createElement('span');
    dot.className = 'dot';
    dot.setAttribute('aria-hidden', 'true');
    // The docked panel's inline-start edge: drag (or arrow keys) to resize.
    const grip = document.createElement('div');
    grip.className = 'grip';
    grip.setAttribute('role', 'separator');
    grip.setAttribute('aria-orientation', 'vertical');
    grip.setAttribute('aria-controls', frame.id);
    grip.setAttribute('aria-label', _t('Resize the Botify chat'));
    grip.tabIndex = 0;

    const session = browser.sessionStorage;
    const local = browser.localStorage;
    const autoOpenKey = `botify:auto-open:${siteKey}`;
    const teaserKey = `botify:teaser-dismissed:${siteKey}`;
    const spotKey = `botify:spot:${siteKey}`;
    const dockKey = `botify:dock:${siteKey}`;

    let look = DEFAULT_LOOK;
    let lookSeen = false;
    let open = false;
    let ready = false;
    let entering = true;
    /** The chat just closed: a face launcher springs back out of the panel, happy. */
    let returning = false;
    /** The drawn face's lean and eye groups while it follows the pointer, else null. */
    let live = null;
    let spot = readSpot(stored(local, spotKey, null));
    const dockState = stored(local, dockKey, {});
    let docked = dockState?.docked === true;
    let width = dockWidth(dockState?.width, window.innerWidth || 1280);
    let teaser = null;
    let teasing = false;
    let teaserDismissed = stored(session, teaserKey, false) === true;
    let timers = [];
    let drag = null;
    let swallowClick = false;
    /** The records ticked in the current list, as the list reported them. */
    let selection = null;

    /** The look as placed on this page: a dragged spot wins while the site allows dragging. */
    const placed = () => {
      if (!spot || !look.draggable) return look;
      const size = LAUNCHER_PX[look.size];
      const y = Math.min(spot.y, Math.max(EDGE_PX, (window.innerHeight || 800) - size - EDGE_PX));
      return { ...look, position: spot.side, offsetY: y };
    };
    const dark = () => look.mode === 'dark' || (look.mode === 'auto' && odooScheme() === 'dark');
    /** The avatar picture, only from the Botify frame's own origin (no other host is contacted). */
    const avatar = () => {
      if (look.style !== 'avatar' || !look.avatarUrl) return null;
      try {
        return new URL(look.avatarUrl).origin === url.origin ? look.avatarUrl : null;
      } catch {
        return null;
      }
    };
    /** The drawn persona of an avatar launcher, if the site has one. */
    const agent = () =>
      look.style === 'avatar' && look.avatar?.kind === 'agent' ? look.avatar : null;
    /**
     * The launcher is a face (the drawn agent or the picture) instead of an icon: the bare shape,
     * which hides while the chat is open (the panel grows out of its spot and has its own close).
     */
    const faced = () => agent() !== null || avatar() !== null;
    const glyph = () => {
      live = null;
      if (agent()) {
        const face = agentFace(agent());
        // Pictures, reduced motion and `motion: none` keep the face still.
        if (look.motion !== 'none' && !reducedMotion()) live = face;
        return face.svg;
      }
      const picture = avatar();
      if (!picture) return icon(open ? CLOSE_ICON : ICONS[look.icon]);
      const img = document.createElement('img');
      img.className =
        look.avatar?.kind === 'image' && look.avatar.frame === 'rounded' ? 'face rounded' : 'face';
      img.alt = '';
      img.referrerPolicy = 'no-referrer';
      img.src = picture;
      img.addEventListener('error', () => {
        launcher.classList.remove('picture');
        img.replaceWith(icon(ICONS[look.icon]));
      });
      return img;
    };

    const dismissTeaser = () => {
      teasing = false;
      teaserDismissed = true;
      store(session, teaserKey, true);
      render();
      launcher.focus();
    };
    /** The teaser bubble beside the closed launcher: name and message, plain text, and a ×. */
    const drawTeaser = (shown) => {
      if (!teasing || open || docked || !look.teaser) {
        teaser?.remove();
        teaser = null;
        return;
      }
      if (!teaser) {
        teaser = document.createElement('div');
        const openButton = document.createElement('button');
        openButton.type = 'button';
        openButton.className = 'teaser-open';
        openButton.addEventListener('click', () => setOpen(true, true));
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'teaser-close';
        close.setAttribute('aria-label', _t('Dismiss'));
        close.title = _t('Dismiss');
        close.addEventListener('click', dismissTeaser);
        close.appendChild(icon(CLOSE_ICON));
        teaser.append(openButton, close);
        host.appendChild(teaser);
      }
      const name = document.createElement('span');
      name.className = 'teaser-name';
      name.textContent = look.title;
      const text = document.createElement('span');
      text.className = 'teaser-text';
      text.dir = 'auto';
      text.textContent = look.teaser;
      teaser.firstChild.replaceChildren(...(look.title ? [name] : []), text);
      teaser.className = `teaser ${shown.position}`;
      teaser.classList.toggle('no-mobile', look.hideOnMobile);
    };

    /** Draws launcher, teaser and panel from the validated look: only CSS variables and classes. */
    const render = () => {
      const shown = placed();
      const vars = {
        '--bw-primary': look.primary,
        '--bw-on-primary': onColor(look.primary),
        '--bw-ring': `${look.primary}66`,
        '--bw-glow': `${look.primary}55`,
        '--bw-radius': `${look.radius}px`,
        '--bw-size': `${LAUNCHER_PX[look.size]}px`,
        '--bw-ox': `${look.offsetX}px`,
        '--bw-oy': `${shown.offsetY}px`,
        '--bw-width': `${PANEL_PX[look.width]}px`,
        '--bw-dock': `${width}px`,
      };
      for (const [name, value] of Object.entries(vars)) host.style.setProperty(name, value);
      host.className = `o_botify_widget o_botify_${shown.position}`;
      host.classList.toggle('o_botify_dark', dark());
      host.classList.toggle('o_botify_docked', docked);
      host.classList.toggle('o_botify_open', open);
      // Odoo's content makes room for an open docked panel.
      document.body.classList.toggle('o_botify_docked_body', docked && open);
      document.documentElement.style?.setProperty?.('--o-botify-dock', `${width}px`);
      const drop = shown.offsetY + LAUNCHER_PX[look.size] / 2 > (window.innerHeight || 800) / 2;
      frame.classList.toggle('open', open);
      frame.classList.toggle('drop', drop && !docked);
      frame.setAttribute('aria-hidden', String(!open));
      grip.setAttribute('aria-valuemin', String(DOCK_MIN));
      grip.setAttribute('aria-valuemax', String(dockMax(window.innerWidth || 1280)));
      grip.setAttribute('aria-valuenow', String(width));
      const text = look.style === 'label' && look.label && !open ? look.label : null;
      launcher.className = 'launcher';
      launcher.classList.toggle('pill', text !== null);
      launcher.classList.toggle('open', open);
      launcher.classList.toggle('no-mobile', look.hideOnMobile);
      launcher.classList.toggle('movable', look.draggable && !open);
      launcher.classList.toggle('enter', entering);
      launcher.classList.toggle('bounce', look.animation === 'bounce');
      launcher.classList.toggle('pulse', look.animation === 'pulse' && !open);
      const face = glyph();
      launcher.classList.toggle('picture', faced());
      launcher.classList.toggle('live', live !== null);
      launcher.classList.toggle('back', returning && faced() && !open);
      host.classList.toggle('o_botify_face', faced());
      // A hidden face is out of the tab order; Alt+Shift+B and the frame's own close still work.
      launcher.inert = faced() && open;
      const nodes = [face];
      if (text) {
        const span = document.createElement('span');
        span.className = 'text';
        span.dir = 'auto';
        span.textContent = text;
        nodes.push(span);
      }
      if (look.online && !open) nodes.push(dot);
      launcher.replaceChildren(...nodes, badge);
      launcher.setAttribute('aria-expanded', String(open));
      launcher.setAttribute('aria-label', open ? _t('Close Botify chat') : _t('Open Botify chat'));
      drawTeaser(shown);
    };
    launcher.addEventListener('animationend', (event) => {
      if (event.target !== launcher) return;
      if (event.animationName === 'o_botify_back') {
        returning = false;
        launcher.classList.remove('back');
        return;
      }
      entering = false;
      launcher.classList.remove('enter');
    });
    /**
     * The face watches the employee: its eyes follow the pointer anywhere on the page and its body
     * leans toward it (`agent-face.ts` with `followPage`). Inline transforms, so Odoo's RTL
     * stylesheet mirroring never flips the gaze; CSS transitions do the easing.
     */
    let gazeFrame = 0;
    const follow = (event) => {
      if (!live || open || gazeFrame) return;
      const { clientX, clientY } = event;
      gazeFrame = browser.requestAnimationFrame(() => {
        gazeFrame = 0;
        if (!live) return;
        const box = launcher.getBoundingClientRect();
        const reach = Math.max(320, Math.min(window.innerWidth, window.innerHeight) * 0.6);
        const toward = (delta) => Math.max(-1, Math.min(1, (delta / reach) * 1.4));
        const amp = look.motion === 'calm' ? 0.45 : 1;
        const x = toward(clientX - (box.left + box.width / 2)) * amp;
        const y = toward(clientY - (box.top + box.height / 2)) * amp;
        live.lean.style.transform = `translate(${x * 9}px, ${y * 4}px) rotate(${x * 6}deg)`;
        live.eyes.style.transform = `translate(${x * 22}px, ${y * 15}px)`;
      });
    };
    window.addEventListener('pointermove', follow, { passive: true });

    const post = (type, payload) => {
      if (ready)
        frame.contentWindow?.postMessage({ botify: PROTOCOL_VERSION, type, payload }, url.origin);
    };
    /** Auto-open is once per browser session, and never after the employee opened or closed it. */
    const markAutoOpen = () => store(session, autoOpenKey, true);
    /** `tell`: the change came from Odoo's side, so the frame hears of it. */
    const setOpen = (next, tell = false) => {
      if (next === open) return;
      open = next;
      markAutoOpen();
      if (open) teasing = false;
      returning = !open;
      render();
      if (tell) post(open ? 'open' : 'close', null);
      if (!open) launcher.focus();
    };
    const toggle = () => setOpen(!open, true);
    launcher.addEventListener('click', () => {
      if (swallowClick) return;
      toggle();
    });

    const setDocked = (next) => {
      docked = next;
      store(local, dockKey, { docked, width });
      render();
      post('layout', { docked });
    };
    const resize = (next) => {
      width = dockWidth(next, window.innerWidth || 1280);
      render();
    };
    // Odoo marks a right-to-left language on the body (`o_rtl`), not on <html dir>.
    const rtl = () =>
      document.body.classList.contains('o_rtl') || document.documentElement.dir === 'rtl';
    grip.addEventListener('pointerdown', (event) => {
      grip.setPointerCapture?.(event.pointerId);
      host.classList.add('o_botify_resizing');
    });
    grip.addEventListener('pointermove', (event) => {
      if (!grip.hasPointerCapture?.(event.pointerId)) return;
      resize(rtl() ? event.clientX : (window.innerWidth || 1280) - event.clientX);
    });
    const endResize = (event) => {
      if (grip.hasPointerCapture?.(event.pointerId)) grip.releasePointerCapture(event.pointerId);
      host.classList.remove('o_botify_resizing');
      store(local, dockKey, { docked, width });
    };
    grip.addEventListener('pointerup', endResize);
    grip.addEventListener('pointercancel', endResize);
    grip.addEventListener('keydown', (event) => {
      const step = { ArrowLeft: 24, ArrowRight: -24 }[event.key];
      if (!step) return;
      event.preventDefault();
      resize(width + (rtl() ? -step : step));
      store(local, dockKey, { docked, width });
    });

    // A launcher the employee may move (`launcher.draggable`), as on websites.
    launcher.addEventListener('pointerdown', (event) => {
      if (!look.draggable || open || event.button !== 0) return;
      drag = { id: event.pointerId, x: event.clientX, y: event.clientY, moving: false };
      launcher.setPointerCapture?.(event.pointerId);
    });
    launcher.addEventListener('pointermove', (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (!drag.moving && Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) return;
      drag.moving = true;
      launcher.classList.add('dragging');
      launcher.style.transform = `translate(${dx}px, ${dy}px)`;
    });
    const endDrag = (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      const moving = drag.moving;
      drag = null;
      if (launcher.hasPointerCapture?.(event.pointerId))
        launcher.releasePointerCapture(event.pointerId);
      if (!moving) return;
      const box = launcher.getBoundingClientRect();
      launcher.style.transform = '';
      launcher.classList.remove('dragging');
      if (event.type === 'pointercancel') return;
      swallowClick = true;
      browser.setTimeout(() => {
        swallowClick = false;
      }, 0);
      // Odoo mirrors its stylesheets for RTL languages, so a side is the mirror there.
      const onLeft = box.left + box.width / 2 < window.innerWidth / 2;
      const side = onLeft !== rtl() ? 'left' : 'right';
      const y = Math.min(
        Math.max(window.innerHeight - box.bottom, EDGE_PX),
        window.innerHeight - box.height - EDGE_PX,
      );
      spot = { side, y: Math.round(y) };
      store(local, spotKey, spot);
      render();
    };
    launcher.addEventListener('pointerup', endDrag);
    launcher.addEventListener('pointercancel', endDrag);

    /** A look arrived: (re)schedule the teaser and auto-open its settings ask for. */
    const schedule = () => {
      for (const timer of timers) browser.clearTimeout?.(timer);
      timers = [];
      if (look.teaser && !teaserDismissed && !open && !lookSeen) {
        timers.push(
          browser.setTimeout(() => {
            teasing = !open && !teaserDismissed;
            render();
          }, 3000),
        );
      }
      if (look.autoOpenSeconds > 0 && stored(session, autoOpenKey, false) !== true) {
        timers.push(browser.setTimeout(() => setOpen(true, true), look.autoOpenSeconds * 1000));
      }
      lookSeen = true;
    };

    const freshAssertion = async () => {
      const fresh = await call(IDENTITY, {});
      if (
        fresh?.ok &&
        fresh.result?.frameUrl === frameUrl &&
        fresh.result.siteKey === siteKey &&
        typeof fresh.result.assertion === 'string'
      ) {
        return fresh.result.assertion;
      }
      return null;
    };
    const executeGrant = async ({ callId, args: { grant, refreshCsrf } }) => {
      // Botify sets this on its one retry after a CSRF refusal; nothing ran the first time.
      if (refreshCsrf === true) await refreshCsrfToken();
      const answer = await call(EXECUTE, {
        grant_token: grant,
        context: { allowed_company_ids: user.activeCompanies.map((company) => company.id) },
      });
      const result = answer?.ok
        ? { ok: true, result: answer.result }
        : {
            ok: false,
            error: answer?.error ?? { code: 'INTERNAL', message: _t('Odoo could not answer') },
          };
      post('action.result', {
        callId,
        ok: true,
        result: { ...result, ...(answer?.replayed === true ? { replayed: true } : {}) },
      });
      if (answer?.ok && answer.client?.action) {
        // Only Odoo opens the record. The frame receives the operation result.
        await action.doAction(answer.client.action);
      }
    };

    // Untrusted page data for the agent, never authority. Odoo reloads on company switches.
    const setContext = () => {
      if (ready) post('context', pageContext(action, selection));
    };
    // A list reports its ticked records (`botify_selection.js`); only IDs, capped.
    env.bus.addEventListener('BOTIFY:SELECTION', ({ detail }) => {
      const ids = Array.isArray(detail?.ids)
        ? detail.ids.filter((id) => Number.isSafeInteger(id) && id > 0).slice(0, MAX_SELECTED)
        : [];
      selection = typeof detail?.model === 'string' ? { model: detail.model, ids } : null;
      setContext();
    });
    // Back/forward and internal <a href> clicks.
    routerBus.addEventListener('ROUTE_CHANGE', setContext);
    // App/menu doAction: controller is committed here; the router push is later.
    env.bus.addEventListener('ACTION_MANAGER:UI-UPDATED', setContext);

    // Notifications: Odoo keeps the events; the bus only says "look". Every
    // relay tells the frame, even with nothing leased: another tab may have taken
    // the events. An empty notify refreshes this tab's unread count only once its
    // chat has a session; it never starts one (no identity on page loads).
    let relaying = null;
    const relay = () => {
      if (!ready) return;
      relaying ??= call(PENDING, {})
        .then((pending) => {
          if (pending?.ok && Array.isArray(pending.result?.events)) {
            const events = pending.result.events
              .filter((token) => typeof token === 'string' && token.length <= 8192)
              .slice(0, 10);
            post('notifications', { events });
          }
        })
        .finally(() => {
          relaying = null;
        });
      return relaying;
    };

    const initFrame = async () => {
      const assertion = ready ? await freshAssertion() : first.result.assertion;
      if (!assertion) return;
      ready = true;
      const lang = document.documentElement.lang.toLowerCase();
      post('init', {
        siteKey,
        locale: lang.startsWith('ar') ? 'ar' : lang.startsWith('en') ? 'en' : null,
        identity: { assertion },
        context: pageContext(action, selection),
        actions: [],
        open,
        // An `auto` look follows Odoo's own dark mode; the frame offers docking.
        host: { scheme: odooScheme(), dock: true },
      });
      post('layout', { docked });
      relay();
    };
    const onFrameEvent = async (payload) => {
      if (!hasKeys(payload, ['name', 'data'])) return;
      if (payload.name === 'identity.expired' && hasKeys(payload.data, [])) {
        const assertion = await freshAssertion();
        if (assertion) post('identify', { assertion });
      } else if (payload.name === 'notifications.acked' && isAck(payload.data)) {
        await call(ACK, { acks: payload.data.acks });
      }
    };
    const showUnread = (payload) => {
      if (
        hasKeys(payload, ['count']) &&
        Number.isSafeInteger(payload.count) &&
        payload.count >= 0
      ) {
        badge.textContent = String(payload.count);
        badge.hidden = payload.count === 0;
      }
    };
    const onFrame = async ({ type, payload }) => {
      if (type === 'ready' && payload === null) {
        await initFrame();
        return;
      }
      if (!ready) return;
      switch (type) {
        case 'action.invoke':
          if (isGrantRequest(payload)) await executeGrant(payload);
          break;
        case 'event':
          await onFrameEvent(payload);
          break;
        case 'state':
          if (hasKeys(payload, ['open']) && payload.open === false && open) setOpen(false);
          break;
        case 'layout':
          if (hasKeys(payload, ['docked']) && typeof payload.docked === 'boolean') {
            setDocked(payload.docked);
          }
          break;
        case 'look':
          look = readLook(payload);
          render();
          schedule();
          break;
        case 'unread':
          showUnread(payload);
          break;
      }
    };
    window.addEventListener('message', (event) => {
      if (
        !frame.contentWindow ||
        event.source !== frame.contentWindow ||
        event.origin !== url.origin
      ) {
        return;
      }
      if (
        hasKeys(event.data, ['botify', 'type', 'payload']) &&
        event.data.botify === PROTOCOL_VERSION
      ) {
        return onFrame(event.data);
      }
    });

    bus_service.subscribe('botify_agent/event', relay);
    bus_service.start();
    browser.setInterval(relay, RETRY_MS);

    // Opens and closes the chat from anywhere in Odoo, even while typing in a field.
    hotkey?.add(SHORTCUT, toggle, { global: true, bypassEditableProtection: true });

    frame.src = url.href;
    render();
    host.append(frame, grip, launcher);
    document.body.appendChild(host);
    return { available: true, toggle };
  },
};

registry.category('services').add('botify_agent', botifyAgentService);
