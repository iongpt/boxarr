/**
 * Boxarr Frontend Application
 * Unified JavaScript for all pages
 */

// Get base path from injected variable (set in base.html)
const BASE_PATH = window.BOXARR_BASE_PATH || '';

// Every state-changing request a Boxarr page sends to Boxarr carries this
// header (#136). A page on another site cannot add it: a custom header needs a
// CORS preflight, and Boxarr answers none. So the server takes it as proof that
// the request came from one of its own pages, which it cannot otherwise tell
// over plain http behind a reverse proxy that rewrites Host (browsers send
// Sec-Fetch-Site to https and localhost only). Wrapping fetch() covers every
// page, inline template scripts included, since every page loads this file
// before its own scripts (tests/unit/test_state_changing_requests_marked.py).
// So send requests with fetch(), never XMLHttpRequest, sendBeacon or a form.
//
// The wrapper also watches every answer from Boxarr for a sign-in that has
// run out (#151): see boxarrHandleAuthResponse below.
const BOXARR_REQUEST_HEADER = 'X-Boxarr-Request';

(function() {
    const nativeFetch = window.fetch;
    if (typeof nativeFetch !== 'function') return;
    const SAFE_METHODS = ['GET', 'HEAD', 'OPTIONS'];

    function isBoxarrUrl(url) {
        try {
            return new URL(url, window.location.href).origin === window.location.origin;
        } catch (e) {
            return false;
        }
    }

    function onAuthResponse(response) {
        return boxarrHandleAuthResponse(response);
    }

    window.fetch = function(input, init) {
        const request = typeof Request !== 'undefined' && input instanceof Request ? input : null;
        const method = String((init && init.method) || (request ? request.method : 'GET')).toUpperCase();
        if (!isBoxarrUrl(request ? request.url : String(input))) {
            return nativeFetch.call(window, input, init);
        }
        if (SAFE_METHODS.includes(method)) {
            const answer = nativeFetch.call(window, input, init);
            // A check that expects a 401 and explains it itself (the session
            // check after sign-in is turned on) asks for no banner.
            return init && init.boxarrQuietAuth ? answer : answer.then(onAuthResponse);
        }
        let headers = (init && init.headers) || (request ? request.headers : {});
        if (typeof Headers !== 'undefined' && headers instanceof Headers) {
            headers = new Headers(headers);
            headers.set(BOXARR_REQUEST_HEADER, '1');
        } else if (Array.isArray(headers)) {
            headers = headers.concat([[BOXARR_REQUEST_HEADER, '1']]);
        } else {
            headers = Object.assign({}, headers, { [BOXARR_REQUEST_HEADER]: '1' });
        }
        return nativeFetch.call(window, input, Object.assign({}, init, { headers: headers }))
            .then(onAuthResponse);
    };
})();

// ==========================================
// Sign-in (#151)
// ==========================================

// Requests that carry this header do not count as activity: pollers send it,
// so a tab left open still signs out when its session runs out.
const BOXARR_BACKGROUND_HEADER = 'X-Boxarr-Background';

function boxarrIsLoginPage() {
    const body = document.body;
    return !!(body && typeof body.getAttribute === 'function'
        && body.getAttribute('data-page') === 'login');
}

let boxarrSessionExpiredShown = false;

// A 401 that asks for a sign-in (X-Boxarr-Auth: login-required) shows one
// banner linking to the login page, and stops the page's pollers. It never
// navigates by itself, so unsaved input (the long Settings form) survives,
// and the caller still gets the response to show its own message.
function boxarrHandleAuthResponse(response) {
    if (!response || response.status !== 401) return response;
    const headers = response.headers;
    if (!headers || typeof headers.get !== 'function') return response;
    if (headers.get('X-Boxarr-Auth') !== 'login-required') return response;
    if (boxarrSessionExpiredShown || boxarrIsLoginPage()) return response;
    boxarrSessionExpiredShown = true;
    try {
        boxarrShowSessionExpired();
    } catch (e) {
        // The banner is a courtesy: the caller still shows its own error.
    }
    try {
        if (typeof CustomEvent === 'function' && typeof document.dispatchEvent === 'function') {
            document.dispatchEvent(new CustomEvent('boxarr:session-expired'));
        }
    } catch (e) {
        // Pollers keep running; each answer is still a 401.
    }
    return response;
}

// The login page, and back to this page (path and query) afterwards.
function boxarrLoginUrl() {
    const here = getPathWithoutBase() + (window.location.search || '');
    return makeUrl('/login') + '?next=' + encodeURIComponent(here);
}

function boxarrShowSessionExpired() {
    if (!document.body || document.getElementById('sessionExpiredBanner')) return;
    const banner = document.createElement('div');
    banner.id = 'sessionExpiredBanner';
    banner.setAttribute('role', 'alert');
    banner.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:10000;'
        + 'padding:0.75rem 1rem;background:#f56565;color:#fff;text-align:center;'
        + 'font-weight:500;overflow-wrap:anywhere;';
    banner.appendChild(document.createTextNode('Your session has expired. '));
    const link = document.createElement('a');
    link.href = boxarrLoginUrl();
    link.textContent = 'Sign in again';
    link.style.cssText = 'color:#fff;text-decoration:underline;';
    banner.appendChild(link);
    document.body.insertBefore(banner, document.body.firstChild);
}

// A sign-in worked but its cookie did not come back (A4): say why, from what
// the server said about the cookie (path, secure) and what this page sees.
// ``lead`` starts the sentence: "Signed in" or "Sign-in is on".
function boxarrCookieProblem(cookie, lead) {
    cookie = cookie || {};
    lead = lead || 'Signed in';
    if (cookie.secure && window.location.protocol !== 'https:') {
        return lead + ', but the browser dropped the sign-in cookie: it is marked Secure '
            + 'and this page is plain http. Open Boxarr over https, or set '
            + 'BOXARR_AUTH_COOKIE_SECURE to auto.';
    }
    let framed = false;
    try {
        framed = window.top !== window.self;
    } catch (e) {
        framed = true;
    }
    if (framed) {
        return lead + ', but the browser blocked the sign-in cookie in this frame. '
            + 'A dashboard on another site (Organizr, Homarr) cannot keep Boxarr signed in: '
            + 'open Boxarr in its own tab, or serve both from the same site.';
    }
    if (cookie.path && window.location.pathname.indexOf(cookie.path) !== 0) {
        return lead + ', but the sign-in cookie is for ' + cookie.path
            + ' and this page is at ' + window.location.pathname
            + '. A reverse proxy may be rewriting the URL base: set BOXARR_URL_BASE '
            + 'to the path the browser sees, and have the proxy pass that path '
            + 'through unchanged.';
    }
    return lead + ', but the browser did not send the sign-in cookie back. '
        + 'Cookies may be blocked for this site, or a reverse proxy may have '
        + "rewritten the cookie's Path (for example nginx proxy_cookie_path). "
        + 'Allow cookies for this site, or have the proxy pass the cookie '
        + 'unchanged, and try again.';
}

// Where to go after signing in: the server's answer, if it stays inside this
// Boxarr (BASE_PATH) and passes the same check as the server's. Else home.
function boxarrSafeRedirect(redirect) {
    const home = BASE_PATH + '/';
    if (typeof redirect !== 'string' || redirect.indexOf(home) !== 0) return home;
    const rest = redirect.slice(BASE_PATH.length);
    return boxarrValidateNext(rest) === rest ? redirect : home;
}

// The JavaScript twin of src/api/auth/redirects.py validate_next(): both run
// tests/fixtures/auth/redirect_vectors.json. Returns the target, or '/'.
const BOXARR_NEXT_FALLBACK = '/';
const BOXARR_NEXT_MAX_LENGTH = 2048;

function boxarrNextAcceptable(target) {
    if (target.charAt(0) !== '/' || target.slice(0, 2) === '//') return false;
    if (target.indexOf('\\') !== -1) return false;
    for (let i = 0; i < target.length; i++) {
        const code = target.charCodeAt(i);
        if (code < 0x20 || code >= 0x7f) return false;
    }
    const delimiters = ['/', '?', '#']
        .map(function(c) { return target.indexOf(c); })
        .filter(function(i) { return i >= 0; });
    const colon = target.indexOf(':');
    if (colon >= 0 && colon < Math.min.apply(null, delimiters)) return false;
    const path = target.split(/[?#]/, 1)[0];
    if (path === '/login' || path.indexOf('/login/') === 0) return false;
    if (path === '/api' || path.indexOf('/api/') === 0) return false;
    if (path.split('/').some(function(s) { return s === '.' || s === '..'; })) return false;
    return true;
}

function boxarrValidateNext(value) {
    if (typeof value !== 'string' || value.length > BOXARR_NEXT_MAX_LENGTH) return BOXARR_NEXT_FALLBACK;
    // A browser strips a trailing space before it resolves a URL.
    if (value.indexOf(' ') !== -1) return BOXARR_NEXT_FALLBACK;
    if (/%(?![0-9A-Fa-f]{2})/.test(value)) return BOXARR_NEXT_FALLBACK;
    let decoded;
    try {
        decoded = decodeURIComponent(value);
    } catch (e) {
        return BOXARR_NEXT_FALLBACK;  // not UTF-8
    }
    return boxarrNextAcceptable(value) && boxarrNextAcceptable(decoded) ? value : BOXARR_NEXT_FALLBACK;
}

// The logout control (navbar and Settings header): POST, never a link, so
// another site cannot sign anyone out with a GET.
function boxarrSignOut() {
    fetch(apiUrl('/auth/logout'), { method: 'POST' })
        .catch(function() { return null; })
        .then(function() {
            window.location.assign(makeUrl('/login'));
        });
}

// ==========================================
// Settings → Security (#151)
// ==========================================
//
// The section in setup.html posts JSON to /api/auth/*. Its form has no
// method and its inputs no name, so nothing is sent without this code. A
// field the environment sets is readonly or disabled and never sent (the
// server refuses it, naming the variable). Every message is set with
// textContent: none of it is markup.

// The values the page was rendered with: a save sends only what changed,
// so a setting left alone keeps its default.
let boxarrSecurityInitial = null;

const BOXARR_SECURITY_FIELDS = {
    trusted_proxies: 'securityTrustedProxies',
    cookie_secure: 'securityCookieSecure',
    session_hours: 'securitySessionHours',
    remember_days: 'securityRememberDays'
};

// An input the page lets the user change: not one the environment sets.
function boxarrSecurityField(id) {
    const el = document.getElementById(id);
    if (!el || el.disabled || el.readOnly) return null;
    if (typeof el.hasAttribute === 'function' && el.hasAttribute('readonly')) return null;
    return el;
}

function boxarrSecurityValue(id) {
    const el = document.getElementById(id);
    return el && typeof el.value === 'string' ? el.value : '';
}

function boxarrSecurityInEffect() {
    const form = document.getElementById('securityForm');
    return !!(form && form.getAttribute('data-in-effect') === 'true');
}

function boxarrSecurityMessage(text, kind) {
    const box = document.getElementById('securityMessage');
    if (!box) return;
    box.textContent = text || '';
    box.className = 'security-message' + (kind ? ' security-message-' + kind : '');
    box.hidden = !text;
}

// The server's message (it never repeats what was typed), else a fallback.
function boxarrSecurityFailure(data, status, fallback) {
    if (data && typeof data.message === 'string' && data.message) return data.message;
    if (data && typeof data.detail === 'string' && data.detail) return data.detail;
    return fallback + (status ? ' (HTTP ' + status + ')' : '') + '.';
}

function boxarrSecurityFocus(field) {
    const ids = {
        method: 'securityMethod',
        username: 'securityUsername',
        new_password: 'securityNewPassword',
        confirm_password: 'securityConfirmPassword',
        current_password: 'securityCurrentPassword',
        widgets: 'securityWidgets',
        trusted_proxies: 'securityTrustedProxies',
        cookie_secure: 'securityCookieSecure',
        session_hours: 'securitySessionHours',
        remember_days: 'securityRememberDays'
    };
    const el = ids[field] ? document.getElementById(ids[field]) : null;
    if (!el) return;
    const advanced = document.getElementById('securityAdvanced');
    if (advanced && typeof advanced.contains === 'function' && advanced.contains(el)) {
        advanced.open = true;
    }
    // The cursor goes to the field, but the page stays on the message,
    // which says what is wrong: the field may sit far above it (Sign-in is
    // the first thing in the section).
    if (typeof el.focus === 'function') el.focus({ preventScroll: true });
    boxarrSecurityRevealMessage();
}

// Bring the message under the Save button into view, if it is out of it.
function boxarrSecurityRevealMessage() {
    const box = document.getElementById('securityMessage');
    if (box && !box.hidden && typeof box.scrollIntoView === 'function') {
        box.scrollIntoView({ block: 'nearest' });
    }
}

// The widgets' own message, next to Regenerate (the form's is above it,
// out of view on a phone); the form's message is cleared.
function boxarrWidgetMessage(text, kind) {
    const box = document.getElementById('securityWidgetMessage');
    if (!box) {
        boxarrSecurityMessage(text, kind);
        return;
    }
    boxarrSecurityMessage('', null);
    box.textContent = text || '';
    box.className = 'security-message' + (kind ? ' security-message-' + kind : '');
    box.hidden = !text;
}

function boxarrSecurityClearPasswords() {
    ['securityNewPassword', 'securityConfirmPassword', 'securityCurrentPassword'].forEach(function(id) {
        const el = document.getElementById(id);
        if (el) el.value = '';
    });
}

// Send a JSON body to /api/auth/<path>; resolve to {ok, status, data}.
function boxarrSecurityRequest(path, method, body) {
    const init = { method: method, headers: { 'Content-Type': 'application/json' } };
    if (body !== undefined) init.body = JSON.stringify(body);
    return fetch(apiUrl('/auth/' + path), init).then(function(response) {
        return response.json()
            .catch(function() { return null; })
            .then(function(data) {
                return { ok: response.ok, status: response.status, data: data };
            });
    });
}

// What a save says (what changed, what was cleared) survives the reload that
// follows it: kept for this tab, shown once by boxarrInitSecurity.
const BOXARR_SECURITY_NOTICE = 'boxarrSecurityNotice';

function boxarrSecurityReloadSoon() {
    const box = document.getElementById('securityMessage');
    if (box && !box.hidden && box.textContent) {
        const kind = (/security-message-([a-z]+)/.exec(box.className) || [])[1] || '';
        try {
            window.sessionStorage.setItem(BOXARR_SECURITY_NOTICE,
                JSON.stringify({ text: box.textContent, kind: kind }));
        } catch (e) { /* no storage: the message goes with the page */ }
    }
    setTimeout(function() { window.location.reload(); }, 1200);
}

function boxarrSecurityShowNotice() {
    let notice = null;
    try {
        const saved = window.sessionStorage.getItem(BOXARR_SECURITY_NOTICE);
        window.sessionStorage.removeItem(BOXARR_SECURITY_NOTICE);
        notice = saved ? JSON.parse(saved) : null;
    } catch (e) { return; }
    if (!notice || typeof notice.text !== 'string' || !notice.text) return;
    const kind = /^[a-z]+$/.test(notice.kind || '') ? notice.kind : '';
    boxarrSecurityMessage(notice.text, kind);
}

function boxarrInitSecurity() {
    const form = document.getElementById('securityForm');
    if (!form) return;
    boxarrSecurityInitial = {
        username: boxarrSecurityValue('securityUsername'),
        widgets: boxarrSecurityValue('securityWidgets')
    };
    Object.keys(BOXARR_SECURITY_FIELDS).forEach(function(key) {
        boxarrSecurityInitial[key] = boxarrSecurityValue(BOXARR_SECURITY_FIELDS[key]);
    });
    form.addEventListener('submit', boxarrSaveSecurity);
    boxarrSecurityMethodChanged(true);
    boxarrShowEmbedUrls(null);
    boxarrSecurityShowNotice();
    // "Set up login" (the banner) lands here: start with the username.
    if (window.location.hash === '#security' && form.getAttribute('data-state') === 'unset') {
        const username = boxarrSecurityField('securityUsername');
        if (username && typeof username.focus === 'function') {
            username.focus();
            // Once the page has loaded, the browser moves to #security and
            // takes the focus with it (the section cannot hold it, so it
            // lands nowhere). Put it back, unless the owner has moved on.
            const again = function() {
                setTimeout(function() {
                    const active = document.activeElement;
                    if (!active || active === document.body) username.focus();
                }, 0);
            };
            if (document.readyState === 'complete') again();
            else window.addEventListener('load', again);
        }
    }
}

// The method select: the credentials go with forms and external; External
// (#151) brings its note - what it lets in, and whether this request came
// through a trusted proxy - and, when the owner picks it, the reverse proxy
// settings, where the trusted proxies it needs are set.
function boxarrSecurityMethodChanged(initial) {
    const select = document.getElementById('securityMethod');
    const credentials = document.getElementById('securityCredentials');
    if (!select) return;
    if (credentials) credentials.hidden = select.value === 'none';
    const external = select.value === 'external';
    ['securityExternal', 'securityExternalCredentials'].forEach(function(id) {
        const el = document.getElementById(id);
        if (el) el.hidden = !external;
    });
    const advanced = document.getElementById('securityAdvanced');
    if (external && initial !== true && advanced) advanced.open = true;
}

// The body of a save: the method, the credentials when sign-in is to be on
// (forms or external), the current password, and the advanced settings
// that changed.
function boxarrCollectSecurity() {
    const body = {};
    const initial = boxarrSecurityInitial || {};
    const inEffect = boxarrSecurityInEffect();
    const select = boxarrSecurityField('securityMethod');
    const methodEl = document.getElementById('securityMethod');
    const method = methodEl ? methodEl.value : 'forms';
    if (select) body.method = method;
    if (method !== 'none') {
        const username = boxarrSecurityField('securityUsername');
        if (username && (!inEffect || username.value !== initial.username)) {
            body.username = username.value.trim();
        }
        const fresh = boxarrSecurityValue('securityNewPassword');
        const confirm = boxarrSecurityValue('securityConfirmPassword');
        if (fresh || confirm) {
            body.new_password = fresh;
            body.confirm_password = confirm;
        }
        // Turning sign-in on starts auth.json over, the widgets back at
        // public: what the select shows is what that saves, whether or not
        // it was changed. Otherwise only a change is sent.
        const widgets = boxarrSecurityField('securityWidgets');
        const firstEnable = !inEffect && !document.getElementById('securityEnvNone');
        const unchanged = firstEnable ? 'public' : initial.widgets;
        if (widgets && widgets.value !== unchanged) body.widgets = widgets.value;
    }
    const current = boxarrSecurityValue('securityCurrentPassword');
    if (current) body.current_password = current;
    Object.keys(BOXARR_SECURITY_FIELDS).forEach(function(key) {
        const el = boxarrSecurityField(BOXARR_SECURITY_FIELDS[key]);
        if (!el || el.value === initial[key]) return;
        if (key === 'trusted_proxies') {
            body[key] = el.value.split(/[\s,]+/).filter(function(part) { return part; });
        } else if (key === 'cookie_secure') {
            body[key] = el.value;
        } else {
            const text = el.value.trim();
            // Not a whole number: sent as it is, so the server says why.
            body[key] = /^\d+$/.test(text) ? parseInt(text, 10) : text;
        }
    });
    return body;
}

function boxarrSaveSecurity(event) {
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    const button = document.getElementById('securitySaveBtn');
    const body = boxarrCollectSecurity();
    if (button) button.disabled = true;
    boxarrSecurityMessage('Saving…', null);
    return boxarrSecurityRequest('settings', 'POST', body).then(function(result) {
        const data = result.data;
        if (!result.ok || !data || !data.success) {
            if (button) button.disabled = false;
            boxarrSecurityMessage(boxarrSecurityFailure(data, result.status, 'Could not save the security settings'), 'error');
            if (data && data.field) boxarrSecurityFocus(data.field);
            return;
        }
        boxarrSecurityClearPasswords();
        let text = data.message || 'Saved.';
        if (Array.isArray(data.warnings) && data.warnings.length) text += ' ' + data.warnings.join(' ');
        boxarrSecurityMessage(text, 'success');
        if (data.method === 'forms') boxarrSecuritySignInIsOn();
        const next = data.signed_in ? boxarrSecurityCheckSignedIn() : Promise.resolve(true);
        return next.then(function(signedIn) {
            if (!signedIn) {
                // Replaces "... this browser is signed in": it is not.
                boxarrSecurityMessage(boxarrCookieProblem(data.cookie, 'Sign-in is on'), 'error');
                if (data.api_key) {
                    boxarrShowKeyOnce(data.api_key, data.api_key_note, makeUrl('/login'));
                } else {
                    setTimeout(function() { window.location.assign(makeUrl('/login')); }, 2500);
                }
                return;
            }
            if (data.api_key) {
                boxarrShowKeyOnce(data.api_key, data.api_key_note, null);
                return;
            }
            boxarrSecurityReloadSoon();
        });
    }).catch(function() {
        if (button) button.disabled = false;
        boxarrSecurityMessage('Could not reach Boxarr: nothing was saved.', 'error');
    });
}

// Sign-in was just turned on: the "not protected" banner and the status line
// no longer hold (the page reloads only once the new API key has been seen).
function boxarrSecuritySignInIsOn() {
    const banner = document.getElementById('authBanner');
    if (banner && banner.parentNode) banner.parentNode.removeChild(banner);
    const status = document.getElementById('securityStatus');
    if (status) status.textContent = 'Sign-in is on.';
}

// After sign-in was turned on: whether this browser kept its new session.
// Its 401 is expected when it did not, and explained in the message, so it
// does not show the "session expired" banner.
function boxarrSecurityCheckSignedIn() {
    return fetch(apiUrl('/auth/session'), { boxarrQuietAuth: true })
        .then(function(response) { return response.ok ? response.json() : null; })
        .then(function(data) { return !!(data && data.authenticated); })
        .catch(function() { return true; });  // unknown: the reload will tell
}

// The new API key, shown once; "continue" goes on to ``after`` (or reloads).
function boxarrShowKeyOnce(key, note, after) {
    const box = document.getElementById('securityKeyOnce');
    const value = document.getElementById('securityKeyValue');
    if (!box || !value) return;
    value.value = key;
    const noteEl = document.getElementById('securityKeyNote');
    if (noteEl) noteEl.textContent = note || '';
    box.setAttribute('data-after', after || '');
    box.hidden = false;
    if (typeof box.scrollIntoView === 'function') box.scrollIntoView({ block: 'center' });
    if (typeof value.select === 'function') value.select();
}

function boxarrSecurityContinue() {
    const box = document.getElementById('securityKeyOnce');
    const value = document.getElementById('securityKeyValue');
    const after = box ? box.getAttribute('data-after') : '';
    if (value) value.value = '';
    if (box) box.hidden = true;
    if (after) {
        window.location.assign(after);
    } else {
        window.location.reload();
    }
}

function boxarrCopyKey() {
    boxarrCopyInput(document.getElementById('securityKeyValue'), document.getElementById('securityKeyCopy'));
}

// The widgets' Copy buttons name their input in data-target.
function boxarrCopyEmbed(button) {
    const id = button && typeof button.getAttribute === 'function' ? button.getAttribute('data-target') : null;
    boxarrCopyInput(id ? document.getElementById(id) : null, button);
}

function boxarrCopyInput(value, button) {
    if (!value) return;
    function done(ok) {
        if (button) button.textContent = ok ? 'Copied' : 'Select and copy it';
    }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        navigator.clipboard.writeText(value.value).then(function() { done(true); }, function() { done(false); });
        return;
    }
    try {
        value.select();
        done(document.execCommand('copy'));
    } catch (e) {
        done(false);
    }
}

// The widgets' embed URLs. The page holds each as a path (the URL base, the
// route and, in token mode, the token), and shows it whole, from the origin
// this browser reached Boxarr at: what a dashboard on the same network uses.
// ``paths`` ({html, json}) replaces them after the token was regenerated.
function boxarrShowEmbedUrls(paths) {
    [['securityWidgetHtml', 'html'], ['securityWidgetJson', 'json']].forEach(function(pair) {
        const el = document.getElementById(pair[0]);
        if (!el) return;
        const path = paths ? paths[pair[1]] : el.getAttribute('data-embed-path');
        if (typeof path !== 'string' || path.charAt(0) !== '/' || path.charAt(1) === '/') return;
        el.setAttribute('data-embed-path', path);
        el.value = window.location.origin + path;
    });
}

// Create the widget token, or replace it: the current password first, and a
// confirmation before the old embed URLs stop working.
function boxarrWidgetTokenRegenerate() {
    const button = document.getElementById('securityWidgetToken');
    const replacing = !!(button && button.getAttribute('data-has-token') === 'true');
    const proof = boxarrSecurityProof();
    if (!proof) return Promise.resolve();
    if (replacing && !window.confirm('Regenerate the widget token? Embeds that use the old one stop working at once: update their URL wherever it is used.')) {
        return Promise.resolve();
    }
    if (button) button.disabled = true;
    return boxarrSecurityRequest('widget-token', 'POST', proof).then(function(result) {
        if (button) button.disabled = false;
        const data = result.data;
        if (!result.ok || !data || !data.success) {
            boxarrSecurityMessage(boxarrSecurityFailure(data, result.status, 'Could not make a widget token'), 'error');
            if (data && data.field) boxarrSecurityFocus(data.field);
            return;
        }
        boxarrSecurityClearPasswords();
        boxarrWidgetMessage(data.message || 'Widget token created.', 'success');
        if (document.getElementById('securityWidgetHtml') && data.embed) {
            boxarrShowEmbedUrls(data.embed);
        } else {
            boxarrSecurityReloadSoon();  // the first token: the page shows its URLs
        }
    }).catch(function() {
        if (button) button.disabled = false;
        boxarrSecurityMessage('Could not reach Boxarr: the widget token was not changed.', 'error');
    });
}

// The key, the widget token and Sign out everywhere ask for the current
// password in the form: the body to send with it, or null when it is
// missing. Under External with no password set the form has no such field
// (the proxy alone may make changes), and nothing is sent.
function boxarrSecurityProof() {
    if (!document.getElementById('securityCurrentPassword')) return {};
    const current = boxarrSecurityValue('securityCurrentPassword');
    if (!current) {
        boxarrSecurityMessage('Enter your current password first.', 'error');
        boxarrSecurityFocus('current_password');
        return null;
    }
    return { current_password: current };
}

function boxarrApiKeyCreate() {
    const button = document.getElementById('securityApiKeyCreate');
    const replacing = !!(button && button.getAttribute('data-has-key') === 'true');
    const proof = boxarrSecurityProof();
    if (!proof) return Promise.resolve();
    if (replacing && !window.confirm('Regenerate the API key? The old key stops working at once: update it wherever it is used.')) {
        return Promise.resolve();
    }
    if (button) button.disabled = true;
    return boxarrSecurityRequest('api-key', 'POST', proof).then(function(result) {
        if (button) button.disabled = false;
        const data = result.data;
        if (!result.ok || !data || !data.api_key) {
            boxarrSecurityMessage(boxarrSecurityFailure(data, result.status, 'Could not make an API key'), 'error');
            if (data && data.field) boxarrSecurityFocus(data.field);
            return;
        }
        boxarrSecurityClearPasswords();
        boxarrSecurityMessage(data.message || 'API key created.', 'success');
        boxarrShowKeyOnce(data.api_key, data.api_key_note, null);
    }).catch(function() {
        if (button) button.disabled = false;
        boxarrSecurityMessage('Could not reach Boxarr: the API key was not changed.', 'error');
    });
}

function boxarrApiKeyRevoke() {
    const proof = boxarrSecurityProof();
    if (!proof) return Promise.resolve();
    if (!window.confirm('Revoke the API key? Anything that still uses it is refused.')) {
        return Promise.resolve();
    }
    return boxarrSecurityRequest('api-key', 'DELETE', proof).then(function(result) {
        const data = result.data;
        if (!result.ok || !data || !data.success) {
            boxarrSecurityMessage(boxarrSecurityFailure(data, result.status, 'Could not revoke the API key'), 'error');
            if (data && data.field) boxarrSecurityFocus(data.field);
            return;
        }
        boxarrSecurityClearPasswords();
        boxarrSecurityMessage(data.message || 'API key revoked.', 'success');
        boxarrSecurityReloadSoon();
    }).catch(function() {
        boxarrSecurityMessage('Could not reach Boxarr: the API key was not changed.', 'error');
    });
}

function boxarrSignOutEverywhere() {
    const proof = boxarrSecurityProof();
    if (!proof) return Promise.resolve();
    if (!window.confirm('Sign out every browser and device? This one stays signed in.')) {
        return Promise.resolve();
    }
    return boxarrSecurityRequest('sessions/revoke-all', 'POST', proof).then(function(result) {
        const data = result.data;
        if (!result.ok || !data || !data.success) {
            boxarrSecurityMessage(boxarrSecurityFailure(data, result.status, 'Could not sign out everywhere'), 'error');
            if (data && data.field) boxarrSecurityFocus(data.field);
            return;
        }
        boxarrSecurityClearPasswords();
        boxarrSecurityMessage(data.message || 'Signed out everywhere.', 'success');
        boxarrSecurityReloadSoon();
    }).catch(function() {
        boxarrSecurityMessage('Could not reach Boxarr: no one was signed out.', 'error');
    });
}

// The banner's "Keep it open": saved at once; the page stays as it is (the
// Settings form may hold unsaved changes), without the banner.
function boxarrKeepOpen(button) {
    if (!window.confirm('Keep Boxarr open? Anyone who can reach it can use it and change Radarr. You can turn sign-in on later in Settings → Security.')) {
        return Promise.resolve();
    }
    if (button) button.disabled = true;
    return boxarrSecurityRequest('keep-open', 'POST').then(function(result) {
        const data = result.data;
        if (!result.ok || !data || !data.success) {
            if (button) button.disabled = false;
            window.alert(boxarrSecurityFailure(data, result.status, 'Could not save the choice'));
            return;
        }
        const banner = document.getElementById('authBanner');
        if (banner && banner.parentNode) banner.parentNode.removeChild(banner);
        const status = document.getElementById('securityStatus');
        if (status) status.textContent = 'Sign-in is off, by your choice: anyone who can reach Boxarr can use it and change Radarr.';
        const form = document.getElementById('securityForm');
        if (form) form.setAttribute('data-state', 'none');
        const select = document.getElementById('securityMethod');
        if (select) {
            select.value = 'none';
            boxarrSecurityMethodChanged();
        }
    }).catch(function() {
        if (button) button.disabled = false;
        window.alert('Could not reach Boxarr: nothing was saved.');
    });
}

// URL helper functions
function makeUrl(path) {
    // Ensure path starts with /
    if (!path.startsWith('/')) {
        path = '/' + path;
    }
    return BASE_PATH + path;
}

function apiUrl(endpoint) {
    // Ensure endpoint starts with /
    if (!endpoint.startsWith('/')) {
        endpoint = '/' + endpoint;
    }
    return makeUrl('/api' + endpoint);
}

// Read a /scheduler/trigger or /scheduler/update-week response: outcome
// 'success', 'partial' (written, a region failed), 'kept' (an older stored
// week left as it was) or 'failed', with the words for it. See
// update-result.js, which every page loads before this file
// (tests/unit/test_static_cache_busting.py).
function describeUpdateResult(data, httpOk) {
    return window.BoxarrUpdateResult.describe(data, httpOk);
}

// Helper to check if current path matches a given path (handling base path)
function isCurrentPath(targetPath) {
    const currentPath = window.location.pathname;
    const expectedPath = makeUrl(targetPath);
    return currentPath === expectedPath;
}

// Escape admin/user-supplied text before interpolating into innerHTML templates.
function escapeHtml(value) {
    return String(value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

// Helper to get path without base
function getPathWithoutBase() {
    const currentPath = window.location.pathname;
    if (BASE_PATH && currentPath.startsWith(BASE_PATH)) {
        return currentPath.substring(BASE_PATH.length);
    }
    return currentPath;
}

// Scheduler Debug Functions (Global scope for onclick handlers)
function toggleSchedulerDebug() {
    const content = document.getElementById('schedulerDebugContent');
    const icon = document.querySelector('.collapse-icon');
    
    if (content && icon) {
        if (content.style.display === 'none') {
            content.style.display = 'block';
            icon.textContent = '▼';
            refreshSchedulerStatus();
        } else {
            content.style.display = 'none';
            icon.textContent = '▶';
        }
    }
}

// Auto-Add Options Functions
function toggleAutoAddOptions() {
    const checkbox = document.getElementById('autoAdd');
    const options = document.getElementById('autoAddOptions');

    if (checkbox && options) {
        if (checkbox.checked) {
            options.classList.add('active');
        } else {
            options.classList.remove('active');
        }
    }
    // #minGrossValue lives inside #autoAddOptions, so this collapses it too.
    syncMinGrossDisabled();
}

function toggleGenreFilter() {
    const checkbox = document.getElementById('genreFilterEnabled');
    const options = document.getElementById('genreFilterOptions');
    
    if (checkbox && options) {
        if (checkbox.checked) {
            options.classList.add('active');
        } else {
            options.classList.remove('active');
        }
    }
}

function toggleRatingFilter() {
    const checkbox = document.getElementById('ratingFilterEnabled');
    const options = document.getElementById('ratingFilterOptions');
    
    if (checkbox && options) {
        if (checkbox.checked) {
            options.classList.add('active');
        } else {
            options.classList.remove('active');
        }
    }
}

function toggleLanguageFilter() {
    const checkbox = document.getElementById('languageFilterEnabled');
    const options = document.getElementById('languageFilterOptions');

    if (checkbox && options) {
        if (checkbox.checked) {
            options.classList.add('active');
        } else {
            options.classList.remove('active');
        }
    }
}

function toggleMinGross() {
    const checkbox = document.getElementById('minGrossEnabled');
    const options = document.getElementById('minGrossOptions');

    if (checkbox && options) {
        if (checkbox.checked) {
            options.classList.add('active');
        } else {
            options.classList.remove('active');
        }
    }
    syncMinGrossDisabled();
}

// Keep the threshold input disabled whenever its section is collapsed, the
// way #autoTagText and #minimumAvailability do it. A display:none control is
// still validated - only a disabled one is exempt - so an invalid leftover
// value (e.g. "-5") in the hidden field would keep failing
// form.checkValidity() with no bubble to anchor, silently killing every save.
// The input sits inside BOTH #autoAddOptions and #minGrossOptions, so both
// checkboxes have a say; re-enabling auto-add must not enable it blindly.
function syncMinGrossDisabled() {
    const input = document.getElementById('minGrossValue');
    if (!input) return;

    const autoAdd = document.getElementById('autoAdd');
    const minGrossEnabled = document.getElementById('minGrossEnabled');
    input.disabled = !(autoAdd?.checked && minGrossEnabled?.checked);
}

// ==========================================
// Auto-add filter selections (genre / language)
// ==========================================
// Whitelist and blacklist share one set of checkboxes, so the list for the
// mode that is not on screen exists only here. The server-rendered data-*
// attributes are never rewritten, so reading them back on a mode flip or a
// save would discard in-session edits - and posting [] for the hidden mode
// wiped it outright. State is the single source of truth for both lists.
const filterSelections = {
    genre: { whitelist: new Set(), blacklist: new Set() },
    language: { whitelist: new Set(), blacklist: new Set() }
};

function filterModeFor(kind) {
    const selected = document.querySelector(`input[name="boxarr_features_auto_add_${kind}_filter_mode"]:checked`);
    const mode = selected ? selected.value : (kind === 'genre' ? 'blacklist' : 'whitelist');
    return mode === 'whitelist' ? 'whitelist' : 'blacklist';
}

function filterCheckboxes(kind) {
    return document.querySelectorAll(`[name^="${kind}_"]`);
}

function registerFilterCheckbox(kind, checkbox) {
    const state = filterSelections[kind];
    if (checkbox.dataset[kind + 'Whitelist'] === 'true') state.whitelist.add(checkbox.value);
    if (checkbox.dataset[kind + 'Blacklist'] === 'true') state.blacklist.add(checkbox.value);

    checkbox.addEventListener('change', () => {
        const list = state[filterModeFor(kind)];
        if (checkbox.checked) {
            list.add(checkbox.value);
        } else {
            list.delete(checkbox.value);
        }
    });
}

function configuredFilterValues(kind, mode) {
    // The option grid carries the raw configured lists as JSON. Seeding from
    // those - not only from the per-checkbox data-* attributes - is what keeps
    // a value with no checkbox to toggle (a hand-edited local.yaml genre
    // outside the rendered vocabulary) alive through a save.
    const container = document.getElementById(kind + 'Options');
    if (!container) return [];
    const raw = container.dataset[mode === 'whitelist' ? 'configuredWhitelist' : 'configuredBlacklist'];
    if (!raw) return [];
    try {
        const parsed = JSON.parse(raw);
        return Array.isArray(parsed) ? parsed.filter(v => typeof v === 'string' && v) : [];
    } catch (_) {
        return [];
    }
}

function initFilterSelections(kind) {
    const state = { whitelist: new Set(), blacklist: new Set() };
    configuredFilterValues(kind, 'whitelist').forEach(value => state.whitelist.add(value));
    configuredFilterValues(kind, 'blacklist').forEach(value => state.blacklist.add(value));
    filterSelections[kind] = state;
    filterCheckboxes(kind).forEach(checkbox => registerFilterCheckbox(kind, checkbox));
}

function applyFilterSelections(kind) {
    // Re-check the boxes from state for the mode now on screen.
    const selected = filterSelections[kind][filterModeFor(kind)];
    filterCheckboxes(kind).forEach(checkbox => {
        checkbox.checked = selected.has(checkbox.value);
    });
}

function collectFilterLists(kind, mode) {
    const state = filterSelections[kind];
    const active = mode === 'whitelist' ? 'whitelist' : 'blacklist';
    const rendered = new Set();
    const selected = new Set();

    filterCheckboxes(kind).forEach(checkbox => {
        rendered.add(checkbox.value);
        if (checkbox.checked) selected.add(checkbox.value);
    });

    // Keep configured values that have no checkbox to toggle (a hand-edited
    // local.yaml entry) instead of dropping them on save.
    state[active].forEach(value => {
        if (!rendered.has(value)) selected.add(value);
    });
    state[active] = selected;

    return {
        whitelist: Array.from(state.whitelist),
        blacklist: Array.from(state.blacklist)
    };
}

// ==========================================
// Language picker (searchable option list)
// ==========================================

function languageOptionRows() {
    const container = document.getElementById('languageOptions');
    return container ? Array.from(container.querySelectorAll('.language-option')) : [];
}

function isLanguageRowChecked(row) {
    const checkbox = row.querySelector('input[type="checkbox"]');
    return !!(checkbox && checkbox.checked);
}

function filterLanguageOptions() {
    const search = document.getElementById('languageSearch');
    const term = search ? search.value.trim().toLowerCase() : '';
    languageOptionRows().forEach(row => {
        const name = (row.dataset.languageName || '').toLowerCase();
        // Selected languages are never filtered out of view, so a search can
        // never hide - or appear to drop - a current selection.
        const visible = !term || name.includes(term) || isLanguageRowChecked(row);
        row.style.display = visible ? 'flex' : 'none';
    });
}

function pinSelectedLanguages() {
    const container = document.getElementById('languageOptions');
    if (!container) return;
    const byName = (a, b) => (a.dataset.languageName || '').localeCompare(b.dataset.languageName || '');
    const rows = languageOptionRows();
    const selected = rows.filter(isLanguageRowChecked).sort(byName);
    const rest = rows.filter(row => !isLanguageRowChecked(row)).sort(byName);
    selected.concat(rest).forEach(row => container.appendChild(row));
}

function addLanguageOption(name) {
    const container = document.getElementById('languageOptions');
    if (!container || !name) return null;

    const existing = languageOptionRows().find(row => row.dataset.languageName === name);
    if (existing) return existing.querySelector('input[type="checkbox"]');

    const row = document.createElement('label');
    row.className = 'checkbox-label language-option';
    row.dataset.languageName = name;
    row.style.display = 'flex';
    row.style.alignItems = 'center';
    row.style.gap = '0.5rem';

    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.name = 'language_' + name.replace(/ /g, '_');
    checkbox.value = name;
    checkbox.dataset.languageWhitelist = filterSelections.language.whitelist.has(name) ? 'true' : 'false';
    checkbox.dataset.languageBlacklist = filterSelections.language.blacklist.has(name) ? 'true' : 'false';
    checkbox.checked = filterSelections.language[filterModeFor('language')].has(name);

    const text = document.createElement('span');
    text.textContent = name;

    row.appendChild(checkbox);
    row.appendChild(text);
    container.appendChild(row);
    registerFilterCheckbox('language', checkbox);
    return checkbox;
}

// Merge a language list from Radarr (the connection test or /config/languages)
// into the server-rendered options without disturbing current selections.
function mergeLanguageOptions(names) {
    if (!Array.isArray(names) || !names.length) return;
    if (!document.getElementById('languageOptions')) return;

    const known = new Set(languageOptionRows().map(row => (row.dataset.languageName || '').toLowerCase()));
    names.forEach(name => {
        if (typeof name !== 'string' || !name || known.has(name.toLowerCase())) return;
        known.add(name.toLowerCase());
        addLanguageOption(name);
    });
    pinSelectedLanguages();
    filterLanguageOptions();
}

// ==========================================
// Box office region picker (searchable checkboxes)
// ==========================================

// The selected regions' checkbox values ("domestic" or an area code) in the
// order they will be saved: the configured regions first, in configured
// order (the server renders them checked at the top), then each region the
// user checks appended. A hand-written list is never re-sorted by a save.
let regionSelection = [];

// More selected regions than this read "your N regions" in the language
// suggestion label (web.py's REGION_LABEL_MAX_NAMES).
const REGION_LABEL_MAX_NAMES = 3;

function regionPicker() {
    return document.getElementById('boxOfficeRegionOptions');
}

function regionOptionRows() {
    const picker = regionPicker();
    return picker ? Array.from(picker.querySelectorAll('.region-option')) : [];
}

function regionRowCheckbox(row) {
    return row.querySelector('input[type="checkbox"]');
}

function regionPickerLocked() {
    const picker = regionPicker();
    return !!(picker && picker.dataset.locked === 'true');
}

function regionMaxSelected() {
    const picker = regionPicker();
    const max = picker ? parseInt(picker.dataset.maxRegions || '', 10) : NaN;
    return Number.isFinite(max) && max > 0 ? max : 5;
}

function regionRowByValue(value) {
    return regionOptionRows().find(row => {
        const checkbox = regionRowCheckbox(row);
        return checkbox && checkbox.value === value;
    });
}

// The selected regions as {code, name}, in selection order.
function selectedRegions() {
    return regionSelection.map(value => {
        const row = regionRowByValue(value);
        const checkbox = row ? regionRowCheckbox(row) : null;
        return {
            code: checkbox ? (checkbox.dataset.regionCode || '') : value,
            name: row ? (row.dataset.regionName || value) : value,
        };
    });
}

function regionSelectionLabel(names) {
    return names.length > REGION_LABEL_MAX_NAMES
        ? `your ${names.length} regions`
        : names.join(', ');
}

// Null when the selection can be saved, else what is wrong with it.
function regionSelectionProblem() {
    if (!regionPicker() || regionPickerLocked()) return null;
    const count = regionSelection.length;
    const max = regionMaxSelected();
    if (count === 0) {
        return 'Select at least one box office region';
    }
    if (count > max) {
        return `Select at most ${max} box office regions - ${count} are selected`;
    }
    return null;
}

function renderRegionStatus() {
    const status = document.getElementById('boxOfficeRegionStatus');
    if (!status) return;
    const names = selectedRegions().map(region => region.name);
    let text = `${names.length} of ${regionMaxSelected()} selected`;
    if (names.length) text += `: ${names.join(', ')}`;
    const problem = regionSelectionProblem();
    if (problem) text += ` - ${problem}`;
    status.textContent = text;
    status.style.color = problem ? 'var(--error-color)' : '';
}

// Whether a region row matches a search term: a substring of its name,
// exactly its area code, or the start of one of its other names
// (data-region-aliases, e.g. "uk" for the United Kingdom, "domestic" for the
// US & Canada chart, so "dom" already finds it while the user types).
function regionRowMatches(row, term) {
    const checkbox = regionRowCheckbox(row);
    const name = (row.dataset.regionName || '').toLowerCase();
    const code = checkbox ? (checkbox.dataset.regionCode || '').toLowerCase() : '';
    const aliases = (row.dataset.regionAliases || '').toLowerCase().split('|').filter(Boolean);
    return name.includes(term) || (!!code && code === term) || aliases.some(alias => alias.startsWith(term));
}

// Runs on search input only. A checkbox change never moves or hides a row:
// the rows would shift under the pointer, so a second click would toggle a
// region the user never chose, and keyboard focus would be lost.
function filterRegionOptions() {
    const search = document.getElementById('boxOfficeRegionSearch');
    const term = search ? search.value.trim().toLowerCase() : '';
    regionOptionRows().forEach(row => {
        const checkbox = regionRowCheckbox(row);
        // A selected region is never filtered out of view, so a search can
        // never hide - or appear to drop - part of the selection.
        const visible = !term || regionRowMatches(row, term) || !!(checkbox && checkbox.checked);
        row.style.display = visible ? 'flex' : 'none';
    });
}

// Delegated: one listener on the picker for every checkbox in it. Records
// the selection order and redraws the status and language suggestions; the
// rows stay where they are (the server rendered the configured ones first).
function onRegionPickerChange(e) {
    const checkbox = e.target;
    if (!checkbox || checkbox.type !== 'checkbox') return;
    const value = checkbox.value;
    regionSelection = regionSelection.filter(v => v !== value);
    if (checkbox.checked) regionSelection.push(value);
    renderRegionStatus();
    renderLanguageSuggestions();
}

function initRegionPicker() {
    const picker = regionPicker();
    if (!picker) return;
    // The server renders the configured regions checked, at the top, in
    // configured order - which is the selection order to start from.
    regionSelection = regionOptionRows()
        .map(regionRowCheckbox)
        .filter(checkbox => checkbox && checkbox.checked)
        .map(checkbox => checkbox.value);
    picker.addEventListener('change', onRegionPickerChange);

    const search = document.getElementById('boxOfficeRegionSearch');
    if (search) {
        search.addEventListener('input', filterRegionOptions);
        search.addEventListener('keydown', function(e) {
            // Enter in the search box would implicitly submit the form,
            // saving the whole configuration mid-search.
            if (e.key === 'Enter') e.preventDefault();
        });
    }
    renderRegionStatus();
}

// Rebuild the region suggestion chips from the currently selected regions
// and filter mode. The server paints them once from the *persisted* regions,
// which during first-run setup are not the regions the user just picked.
function renderLanguageSuggestions() {
    const container = document.getElementById('languageSuggestions');
    if (!container) return;

    let map = {};
    try {
        map = JSON.parse(container.dataset.regionLanguages || '{}') || {};
    } catch (_) { /* keep the server-rendered chips */ return; }

    const picker = regionPicker();
    let regionName = container.dataset.regionName || '';
    let suggested = Array.from(container.querySelectorAll('[data-suggested-language]'))
        .map(button => button.dataset.suggestedLanguage);
    if (picker) {
        // The union of the selected regions' languages, in selection order.
        const regions = selectedRegions();
        regionName = regionSelectionLabel(regions.map(region => region.name));
        suggested = [];
        regions.forEach(region => {
            const names = Array.isArray(map[region.code]) ? map[region.code] : [];
            names.forEach(name => {
                if (!suggested.includes(name)) suggested.push(name);
            });
        });
    }

    const label = document.getElementById('languageSuggestionsLabel');
    if (label) {
        // In blacklist mode "+ Norwegian" under "Suggested for Norway" reads
        // as an allow action while it actually excludes the language.
        const prefix = filterModeFor('language') === 'whitelist'
            ? 'Suggested for'
            : 'Local languages for';
        label.textContent = `${prefix} ${regionName}:`;
    }

    container.querySelectorAll('[data-suggested-language]').forEach(b => b.remove());
    suggested.forEach(name => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-sm';
        button.dataset.suggestedLanguage = name;
        button.style.cssText = 'padding: 0.25rem 0.625rem; background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-primary); border-radius: 999px; font-size: 0.8rem; cursor: pointer;';
        button.textContent = '+ ' + name;
        container.appendChild(button);
    });
    container.style.display = suggested.length ? 'flex' : 'none';
}

function addSuggestedLanguage(name) {
    const checkbox = addLanguageOption(name);
    if (!checkbox) return;
    if (!checkbox.checked) {
        checkbox.checked = true;
        checkbox.dispatchEvent(new Event('change'));
    }
    pinSelectedLanguages();
    filterLanguageOptions();
}

function updateLanguageMode() {
    const mode = document.querySelector('input[name="boxarr_features_auto_add_language_filter_mode"]:checked');
    const label = document.getElementById('languageListLabel');

    if (mode && label) {
        label.textContent = mode.value === 'whitelist' ? 'Allowed Languages' : 'Excluded Languages';
        applyFilterSelections('language');
        pinSelectedLanguages();
        filterLanguageOptions();
        renderLanguageSuggestions();
    }
}

// Auto-Tag toggle
function toggleAutoTag() {
    const checkbox = document.getElementById('autoTagEnabled');
    const input = document.getElementById('autoTagText');
    if (checkbox && input) {
        input.disabled = !checkbox.checked;
    }
}

// Minimum Availability toggle
function toggleMinimumAvailability() {
    const checkbox = document.getElementById('minAvailabilityEnabled');
    const select = document.getElementById('minimumAvailability');
    if (checkbox && select) {
        const enabled = checkbox.checked;
        select.disabled = !enabled;
        // Subtle UI cue by changing opacity
        select.style.opacity = enabled ? '1' : '0.6';
    }
}

function updateGenreMode() {
    const mode = document.querySelector('input[name="boxarr_features_auto_add_genre_filter_mode"]:checked');
    const label = document.getElementById('genreListLabel');

    if (mode && label) {
        label.textContent = mode.value === 'whitelist' ? 'Allowed Genres' : 'Excluded Genres';
        // Re-check from state, not the stale server-rendered attributes.
        applyFilterSelections('genre');
    }
}

// The Last Run row's note and tooltip for /scheduler/status's last_run,
// agreeing with the message the run's own update showed:
// - "(7/10 matched)"; "(7/10 matched, France failed)" when the week was
//   written without a region that failed;
// - "(no chart)" when Box Office Mojo had no chart in any of several
//   regions - nothing failed, there was nothing to write;
// - "(failed)", with what failed it on hover. Failed runs are saved too,
//   with no films. So is a stored legacy week kept because a region
//   failed: its tooltip says so ("Kept the existing data ..."), and its
//   history entry does not tell it from a run that failed after keeping it.
function describeLastRun(run) {
    const result = describeUpdateResult(run);
    if (result.outcome === 'no_chart') {
        return { note: '(no chart)', title: result.message };
    }
    if (run.success === false) {
        return { note: '(failed)', title: run.error || '' };
    }
    let note = `${run.matched_count}/${run.total_count} matched`;
    const failed = run.partial
        ? window.BoxarrUpdateResult.failureNote(run.region_status)
        : '';
    if (failed) note += `, ${failed}`;
    return { note: `(${note})`, title: '' };
}

// A scheduler time (ISO, with its offset) in the scheduler's own timezone,
// the one the Update Day and Time are in and the job fires in (#145), rather
// than the browser's. A zone this browser does not know falls back to its own.
function formatSchedulerTime(iso, timeZone) {
    const time = new Date(iso);
    if (timeZone) {
        try {
            return time.toLocaleString(undefined, { timeZone, timeZoneName: 'short' });
        } catch (e) {
            // RangeError: not a timezone this browser knows
        }
    }
    return time.toLocaleString();
}

function refreshSchedulerStatus() {
    fetch(apiUrl('/scheduler/status'))
        .then(response => response.json())
        .then(data => {
            // Update service status
            const serviceStatus = document.getElementById('debugServiceStatus');
            const statusBadge = document.getElementById('schedulerStatusBadge');
            
            if (serviceStatus) {
                if (data.running && data.jobs && data.jobs.length > 0) {
                    serviceStatus.innerHTML = '<span style="color: #48bb78;">✓ Running</span>';
                    if (statusBadge) {
                        statusBadge.innerHTML = '🟢';
                        statusBadge.title = 'Scheduler is running';
                    }
                } else if (data.running) {
                    serviceStatus.innerHTML = '<span style="color: #f6ad55;">⚠ Running (No Jobs)</span>';
                    if (statusBadge) {
                        statusBadge.innerHTML = '🟡';
                        statusBadge.title = 'Scheduler running but no jobs scheduled';
                    }
                } else {
                    serviceStatus.innerHTML = '<span style="color: #f56565;">✗ Not Running</span>';
                    if (statusBadge) {
                        statusBadge.innerHTML = '🔴';
                        statusBadge.title = 'Scheduler is not running';
                    }
                }
            }
            
            // Update next run
            const nextRun = document.getElementById('debugNextRun');
            if (nextRun) {
                if (data.next_run_time) {
                    const nextTime = formatSchedulerTime(data.next_run_time, data.timezone);
                    const timeUntil = data.time_until_next;
                    if (timeUntil) {
                        nextRun.innerHTML = `${nextTime} <small>(in ${timeUntil.days}d ${timeUntil.hours}h ${timeUntil.minutes}m)</small>`;
                    } else {
                        nextRun.innerHTML = nextTime;
                    }
                } else {
                    nextRun.innerHTML = 'No scheduled runs';
                }
            }
            
            // Update last run
            const lastRun = document.getElementById('debugLastRun');
            if (lastRun) {
                if (data.last_run) {
                    const lastTime = new Date(data.last_run.timestamp);
                    const note = document.createElement('small');
                    const described = describeLastRun(data.last_run);
                    note.textContent = described.note;
                    lastRun.title = described.title;
                    lastRun.textContent = `${lastTime.toLocaleString()} `;
                    lastRun.appendChild(note);
                } else {
                    lastRun.innerHTML = 'No previous runs';
                    lastRun.title = '';
                }
            }
            
            // Update active jobs
            const activeJobs = document.getElementById('debugActiveJobs');
            if (activeJobs) {
                activeJobs.innerHTML = data.jobs ? data.jobs.length : '0';
            }
            
            // Update timezone
            const timezone = document.getElementById('debugTimezone');
            if (timezone) {
                timezone.textContent = data.timezone || 'Unknown';
            }
        })
        .catch(error => {
            console.error('Error fetching scheduler status:', error);
            const serviceStatus = document.getElementById('debugServiceStatus');
            if (serviceStatus) {
                serviceStatus.innerHTML = '<span style="color: #f56565;">Error loading status</span>';
            }
        });
}

function triggerScheduler() {
    if (!confirm('Manually trigger box office update now?')) return;
    
    const btn = event.target;
    btn.disabled = true;
    btn.textContent = 'Triggering...';
    
    fetch(apiUrl('/scheduler/trigger'), { method: 'POST' })
        .then(response => response.json())
        .then(data => {
            const result = describeUpdateResult(data);
            if (result.outcome === 'success' || result.outcome === 'partial') {
                let text = `Update completed! Found ${data.movies_found} movies, added ${data.movies_added || 0} new movies.`;
                // e.g. "Updated 2 of 3 regions (FR failed)"
                if (result.summary) text += `\n${result.summary}`;
                alert(text);
                refreshSchedulerStatus();
            } else if (result.outcome === 'kept' || result.outcome === 'no_chart') {
                alert(`Week not updated: ${result.message}`);
                refreshSchedulerStatus();
            } else {
                alert(`Update failed: ${result.message}`);
            }
        })
        .catch(error => {
            alert(`Error: ${error.message}`);
        })
        .finally(() => {
            btn.disabled = false;
            btn.textContent = '▶ Trigger Now';
        });
}

function reloadScheduler() {
    if (!confirm('Reload scheduler with current settings?')) return;
    
    const btn = event.target;
    btn.disabled = true;
    btn.textContent = 'Reloading...';
    
    fetch(apiUrl('/scheduler/reload'), { method: 'POST' })
        .then(response => response.json())
        .then(data => {
            if (data.success) {
                // No next run while automatic updates are off: say that instead.
                alert(data.next_run
                    ? `Scheduler reloaded! Next run: ${formatSchedulerTime(data.next_run, data.timezone)}`
                    : data.message);
                refreshSchedulerStatus();
            } else {
                alert(`Reload failed: ${data.message}`);
            }
        })
        .catch(error => {
            alert(`Error: ${error.message}`);
        })
        .finally(() => {
            btn.disabled = false;
            btn.textContent = '🔄 Reload';
        });
}

(function() {
    'use strict';

    // Global state
    let statusCheckInterval = null;
    let isModalOpen = false;
    let connectionTested = false;

    // ==========================================
    // Core Functions
    // ==========================================

    /**
     * Check connection status to API
     */
    function checkConnection() {
        const statusDot = document.getElementById('statusDot');
        const statusText = document.getElementById('statusText');
        
        // Skip if elements don't exist (e.g., on setup page)
        if (!statusDot || !statusText) return;
        
        fetch(apiUrl('/health'), { headers: { [BOXARR_BACKGROUND_HEADER]: '1' } })
            .then(response => {
                if (response.ok) {
                    statusDot.classList.add('connected');
                    statusDot.classList.remove('error');
                    statusText.textContent = 'Connected';
                } else {
                    throw new Error('Connection failed');
                }
            })
            .catch(error => {
                if (statusDot) {
                    statusDot.classList.add('error');
                    statusDot.classList.remove('connected');
                }
                if (statusText) {
                    statusText.textContent = 'Disconnected';
                }
            });
    }

    /**
     * Check for application updates
     */
    function checkForUpdates() {
        fetch(apiUrl('/config/check-update'))
            .then(response => response.json())
            .then(data => {
                if (data.update_available) {
                    const notification = document.getElementById('updateNotification');
                    const updateText = document.getElementById('updateText');
                    
                    if (notification) {
                        // Set the changelog URL
                        if (data.changelog_url) {
                            notification.href = data.changelog_url;
                        } else if (data.release_url) {
                            notification.href = data.release_url;
                        }
                        
                        // Update the text
                        if (updateText) {
                            updateText.textContent = "See what's changed";
                        }
                        
                        // Show the notification
                        notification.classList.add('show');
                        
                        // Log for debugging
                        console.log(`Update available: v${data.current_version} → v${data.latest_version}`);
                    }
                }
            })
            .catch(error => {
                console.error('Error checking for updates:', error);
            });
    }

    /**
     * Show a temporary message to the user
     */
    function showMessage(message, type = 'info') {
        console.log(`[${type}] ${message}`);
        
        // Create toast notification
        const toast = document.createElement('div');
        toast.className = `toast toast-${type}`;
        toast.textContent = message;
        toast.style.cssText = `
            position: fixed;
            top: 20px;
            right: 20px;
            padding: 1rem 1.5rem;
            background: ${type === 'success' ? '#48bb78' : type === 'error' ? '#f56565' : '#667eea'};
            color: white;
            border-radius: 8px;
            box-shadow: 0 4px 12px rgba(0,0,0,0.15);
            z-index: 10000;
            animation: slideIn 0.3s ease;
        `;
        
        document.body.appendChild(toast);
        
        setTimeout(() => {
            toast.style.animation = 'slideOut 0.3s ease';
            setTimeout(() => toast.remove(), 300);
        }, 3000);
    }

    // ==========================================
    // Dashboard Functions
    // ==========================================
    // updateCurrentWeek, updateHistoricalWeek and fetchHistoricalWeek live in
    // dashboard.html's own script, the only page with their buttons.

    window.showHistoricalUpdate = function() {
        const modal = document.getElementById('historicalModal');
        if (modal) {
            modal.classList.add('show');
            isModalOpen = true;
        }
    };

    window.closeHistoricalUpdate = function() {
        const modal = document.getElementById('historicalModal');
        if (modal) {
            modal.classList.remove('show');
            isModalOpen = false;
        }
    };

    window.closeProgressModal = function() {
        const modal = document.getElementById('progressModal');
        if (modal) {
            modal.classList.remove('show');
            isModalOpen = false;
        }
        window.location.reload();
    };

    window.deleteWeek = function(year, week) {
        if (confirm(`Are you sure you want to delete Week ${week}, ${year}?`)) {
            fetch(apiUrl(`/weeks/${year}/W${week}/delete`), { method: 'DELETE' })
                .then(response => response.json())
                .then(data => {
                    if (data.success) {
                        showMessage('Week deleted successfully', 'success');
                        setTimeout(() => window.location.reload(), 1000);
                    } else {
                        showMessage('Failed to delete week: ' + (data.message || data.error || 'Unknown error'), 'error');
                    }
                })
                .catch(error => {
                    showMessage('Error deleting week: ' + error.message, 'error');
                });
        }
    };

    window.changePageSize = function(newSize) {
        const urlParams = new URLSearchParams(window.location.search);
        urlParams.set('per_page', newSize);
        urlParams.set('page', '1'); // Reset to first page when changing page size
        window.location.href = makeUrl(`/dashboard?${urlParams.toString()}`);
    };

    // ==========================================
    // Weekly Page Functions
    // ==========================================

    // Whether a status request is still waiting for its answer. A poll never
    // starts another one meanwhile: while Radarr hangs, each would wait out
    // radarr_timeout and the page's 5 s polls would pile up until they held
    // every connection the browser allows to Boxarr (#138).
    let statusRequestInFlight = false;

    function updateMovieStatuses() {
        const movieCards = document.querySelectorAll('.movie-card[data-movie-id]');
        const movieIds = Array.from(movieCards)
            .map(card => card.dataset.movieId)
            .filter(id => id && id !== '');

        if (movieIds.length === 0) return;
        if (statusRequestInFlight) return;
        statusRequestInFlight = true;

        fetch(apiUrl('/movies/status'), {
            method: 'POST',
            // A poll: it must not keep an unattended tab signed in.
            headers: { 'Content-Type': 'application/json', [BOXARR_BACKGROUND_HEADER]: '1' },
            body: JSON.stringify({ movie_ids: movieIds })
        })
        .then(response => response.json())
        .then(data => {
            if (data.statuses) {
                Object.entries(data.statuses).forEach(([movieId, status]) => {
                    const card = document.querySelector(`.movie-card[data-movie-id="${movieId}"]`);
                    if (card) {
                        const statusBadge = card.querySelector('.status-badge');
                        if (statusBadge) {
                            // Update status based on response
                            statusBadge.className = 'status-badge';
                            if (status.has_file) {
                                statusBadge.classList.add('downloaded');
                                statusBadge.innerHTML = '✓ Downloaded';
                            } else if (status.status === 'In Cinemas') {
                                statusBadge.classList.add('in-cinemas');
                                statusBadge.innerHTML = '🎬 In Cinemas';
                            } else {
                                statusBadge.classList.add('missing');
                                statusBadge.innerHTML = '⬇ Missing';
                            }
                        }
                        
                        // Update quality profile if changed
                        const qualityInfo = card.querySelector('.quality-profile');
                        if (qualityInfo && status.quality_profile_name) {
                            qualityInfo.textContent = status.quality_profile_name;
                        }
                    }
                });
            }

            // Re-derive the counters once the grid has settled. The hook counts
            // the cards hidden since load, from the bucket the server stamped
            // on each one, so this repaint cannot move a number by itself - it
            // only keeps the row consistent with a grid that just changed.
            if (typeof window.onIgnoredVisibilityChange === 'function') {
                window.onIgnoredVisibilityChange();
            }
        })
        .catch(error => {
            console.error('Error updating statuses:', error);
        })
        .then(() => {
            statusRequestInFlight = false;
        });
    }

    // Root Folder Mapping Functions
    let rootFolderMappings = [];
    let availableRootFolders = [];
    let mappingIdCounter = 0;
    let rootFolderMappingModified = false;
    let originalRootFolderConfig = null;
    
    window.toggleRootFolderMapping = function() {
        const checkbox = document.getElementById('rootFolderMappingEnabled');
        const controls = document.getElementById('rootFolderMappingControls');
        
        if (checkbox && controls) {
            controls.style.display = checkbox.checked ? 'block' : 'none';
            rootFolderMappingModified = true; // Mark as modified when toggled
            
            // Load available root folders if enabling
            if (checkbox.checked) {
                loadAvailableRootFolders();
                loadExistingMappings();
            }
        }
    }
    
    window.loadAvailableRootFolders = function(preserveSelection = false) {
        const folderSelect = document.getElementById('newMappingFolder');
        const previous = preserveSelection && folderSelect ? folderSelect.value : '';
        fetch(apiUrl('/movies/root-folders/available'))
            .then(response => response.json())
            .then(data => {
                availableRootFolders = data.folders || [];
                // Update the new mapping folder dropdown
                if (folderSelect) {
                    folderSelect.innerHTML = '<option value="">Select folder...</option>';
                    availableRootFolders.forEach(folder => {
                        const option = document.createElement('option');
                        option.value = folder;
                        option.textContent = folder;
                        folderSelect.appendChild(option);
                    });
                    if (previous && availableRootFolders.includes(previous)) {
                        folderSelect.value = previous;
                    }
                }
            })
            .catch(error => {
                console.error('Error loading root folders:', error);
                availableRootFolders = [];
            });
    }
    
    window.loadExistingMappings = function() {
        // Load existing mappings from configuration if any
        // This would be populated from the server configuration
        if (rootFolderMappings.length > 0) {
            renderMappingsList();
        }
    }
    
    function reindexMappingPriorities() {
        rootFolderMappings.forEach((m, i) => { m.priority = i; });
    }

    window.addRootFolderMapping = function() {
        const genresSelect = document.getElementById('newMappingGenres');
        const folderSelect = document.getElementById('newMappingFolder');
        
        if (!genresSelect || !folderSelect) return;
        
        // Get selected genres
        const selectedGenres = Array.from(genresSelect.selectedOptions).map(opt => opt.value);
        const folder = folderSelect.value;
        const priority = rootFolderMappings.length; // implicit order index (0-based)
        
        if (selectedGenres.length === 0) {
            showMessage('Please select at least one genre', 'error');
            return;
        }
        
        if (!folder) {
            showMessage('Please select a root folder', 'error');
            return;
        }
        
        // Add to mappings array
        const mapping = {
            id: ++mappingIdCounter,
            genres: selectedGenres,
            root_folder: folder,
            priority: priority
        };
        
        rootFolderMappings.push(mapping);
        rootFolderMappingModified = true; // Mark as modified when adding
        
        // Reset form
        genresSelect.selectedIndex = -1;
        folderSelect.value = '';
        // priority managed automatically
        
        // Re-render list
        renderMappingsList();
        
        showMessage('Rule added successfully', 'success');
    }
    
    window.removeRootFolderMapping = function(mappingId) {
        rootFolderMappings = rootFolderMappings.filter(m => m.id !== mappingId);
        rootFolderMappingModified = true; // Mark as modified when removing
        renderMappingsList();
    }
    
    window.moveMapping = function(mappingId, direction) {
        const index = rootFolderMappings.findIndex(m => m.id === mappingId);
        if (index === -1) return;
        
        if (direction === 'up' && index > 0) {
            [rootFolderMappings[index], rootFolderMappings[index - 1]] = 
            [rootFolderMappings[index - 1], rootFolderMappings[index]];
        } else if (direction === 'down' && index < rootFolderMappings.length - 1) {
            [rootFolderMappings[index], rootFolderMappings[index + 1]] = 
            [rootFolderMappings[index + 1], rootFolderMappings[index]];
        }
        
        // Keep priorities aligned with new order
        reindexMappingPriorities();
        rootFolderMappingModified = true; // Mark as modified when reordering
        renderMappingsList();
    }
    
    window.renderMappingsList = function() {
        const container = document.getElementById('mappingsList');
        if (!container) return;
        
        if (rootFolderMappings.length === 0) {
            container.innerHTML = `
                <div class="empty-state" style="text-align: center; padding: 2rem; color: var(--text-muted);">
                    No rules configured yet. Add your first rule above!
                </div>
            `;
            return;
        }
        
        // Add table header with tooltips (only once, before first item)
        const tableHeader = rootFolderMappings.length > 0 ? `
            <div style="display: grid; grid-template-columns: 2fr auto 2fr 100px 120px; gap: 1rem; padding: 0.5rem 0.75rem; margin-bottom: 0.5rem; font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-muted); border-bottom: 1px solid var(--border-color);">
                <div title="Movie genres that trigger this rule">Genres</div>
                <div></div>
                <div title="Destination folder in Radarr">Target Folder</div>
                <div title="Order index (top to bottom)">Priority</div>
                <div title="Reorder or remove rules" style="text-align: center;">Actions</div>
            </div>
        ` : '';
        
        const rulesHtml = rootFolderMappings.map((mapping, index) => {
            // Check if folder exists in available folders
            const folderExists = availableRootFolders.includes(mapping.root_folder);
            const warningIcon = !folderExists && availableRootFolders.length > 0 ? 
                `<span style="color: #ffa500; margin-left: 0.25rem;" title="Warning: This folder may not exist in Radarr">⚠</span>` : '';
            
            return `
            <div class="mapping-rule" style="display: grid; grid-template-columns: 2fr auto 2fr 100px 120px; gap: 1rem; align-items: center; padding: 0.75rem; margin-bottom: 0.5rem; background: var(--bg-primary); border: 1px solid var(--border-color); border-radius: 6px; transition: background 0.2s;">
                <div style="font-weight: 500; color: var(--text-primary);">
                    ${escapeHtml(mapping.genres.join(', '))}
                </div>
                <div style="color: var(--text-muted); text-align: center;">
                    →
                </div>
                <div style="display: flex; align-items: center; color: var(--primary-color);">
                    <span>${escapeHtml(mapping.root_folder)}</span>
                    ${warningIcon}
                </div>
                <div>
                    <span style="display: inline-block; padding: 0.25rem 0.5rem; background: var(--bg-tertiary); border-radius: 4px; font-size: 0.85rem; color: var(--text-secondary); font-weight: 500;">
                        ${index}
                    </span>
                </div>
                <div style="display: flex; gap: 0.25rem; justify-content: flex-end;">
                    ${index > 0 ? 
                        `<button type="button" class="btn btn-sm" onclick="moveMapping(${mapping.id}, 'up')" 
                                title="Move rule up (higher priority)" 
                                style="padding: 0.375rem 0.5rem; background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-primary); border-radius: 4px; transition: all 0.2s;">
                            ↑
                        </button>` : 
                        `<div style="width: 35px;"></div>`
                    }
                    ${index < rootFolderMappings.length - 1 ? 
                        `<button type="button" class="btn btn-sm" onclick="moveMapping(${mapping.id}, 'down')" 
                                title="Move rule down (lower priority)" 
                                style="padding: 0.375rem 0.5rem; background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-primary); border-radius: 4px; transition: all 0.2s;">
                            ↓
                        </button>` : 
                        `<div style="width: 35px;"></div>`
                    }
                    <button type="button" class="btn btn-sm" onclick="removeRootFolderMapping(${mapping.id})" 
                            title="Remove this rule" 
                            style="padding: 0.375rem 0.5rem; background: #dc3545; color: white; border: 1px solid #dc3545; border-radius: 4px; transition: all 0.2s;">
                        ✕
                    </button>
                </div>
            </div>
            `;
        }).join('');
        
        const helpText = rootFolderMappings.length > 0 ? `
            <div style="margin-top: 1rem; padding: 0.75rem; background: var(--bg-tertiary); border-radius: 4px; font-size: 0.85rem; color: var(--text-muted);">
                <span style="margin-right: 0.5rem;">ℹ️</span>
                Rules are evaluated from top to bottom. The first matching rule wins.
            </div>
        ` : '';
        
        const html = tableHeader + rulesHtml + helpText;
        
        container.innerHTML = html;
        
        // Add hover effects to buttons after rendering
        container.querySelectorAll('button').forEach(btn => {
            if (!btn.style.background.includes('#dc3545')) {
                btn.addEventListener('mouseenter', function() {
                    this.style.background = 'var(--bg-tertiary)';
                });
                btn.addEventListener('mouseleave', function() {
                    this.style.background = 'var(--bg-secondary)';
                });
            }
        });
    }
    
    window.collectRootFolderMappings = function() {
        // Ensure priorities are aligned to current order before collecting
        reindexMappingPriorities();
        return rootFolderMappings.map(m => ({
            genres: m.genres,
            root_folder: m.root_folder,
            priority: m.priority
        }));
    }
    
    // Keep the original function
    window.addToRadarr = function(title, year, buttonElement) {
        if (confirm(`Add "${title}" to Radarr?`)) {
            // Show loading state immediately
            showMessage('Adding movie to Radarr...', 'info');
            
            // Update button to show loading state
            if (buttonElement) {
                const originalText = buttonElement.textContent;
                buttonElement.disabled = true;
                buttonElement.innerHTML = '<span style="display: inline-block; animation: spin 1s linear infinite;">⏳</span> Adding...';
                buttonElement.style.opacity = '0.7';
            }
            
            // Send the card's TMDB id when it has one, so the server adds exactly
            // the film shown rather than the first TMDB hit for its title, and
            // the stored weeks listing that id get linked to it.
            const payload = { title, year };
            const card = buttonElement && buttonElement.closest
                ? buttonElement.closest('.movie-card')
                : null;
            const tmdbId = card ? parseInt(card.dataset.tmdbId, 10) : NaN;
            if (Number.isInteger(tmdbId) && tmdbId > 0) {
                payload.tmdb_id = tmdbId;
            }
            // Without a TMDB id, Box Office Mojo's IMDb id lets the server
            // pick that film from the title search instead of the first hit.
            const bomImdbId = card ? card.dataset.bomImdbId : '';
            if (bomImdbId) {
                payload.imdb_id = bomImdbId;
            }

            fetch(apiUrl('/movies/add'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            })
            .then(response => response.json())
            .then(data => {
                if (data.success) {
                    showMessage('✅ Movie added successfully! Updating status...', 'success');
                    
                    // Force immediate status update instead of waiting for page reload
                    setTimeout(() => {
                        updateMovieStatuses();
                        // Give status update time to complete, then reload
                        setTimeout(() => window.location.reload(), 1000);
                    }, 500);
                } else {
                    // Restore button on error
                    if (buttonElement) {
                        buttonElement.disabled = false;
                        buttonElement.textContent = 'Add to Radarr';
                        buttonElement.style.opacity = '1';
                    }
                    
                    // Use the improved error messages from the API
                    let errorMsg = data.message || 'Failed to add movie';
                    if (data.error) {
                        errorMsg = data.error;
                    }
                    showMessage('❌ ' + errorMsg, 'error');
                }
            })
            .catch(error => {
                // Restore button on network error
                if (buttonElement) {
                    buttonElement.disabled = false;
                    buttonElement.textContent = 'Add to Radarr';
                    buttonElement.style.opacity = '1';
                }
                
                let errorMsg = 'Network error';
                if (error.message.includes('fetch')) {
                    errorMsg = 'Could not reach Boxarr server';
                }
                showMessage('❌ ' + errorMsg + ': ' + error.message, 'error');
            });
        }
    };

    window.upgradeQuality = function(movieId, buttonElement) {
        if (confirm('Upgrade this movie to Ultra-HD quality?')) {
            // Disable button immediately to prevent double-clicks
            if (buttonElement) {
                buttonElement.disabled = true;
                buttonElement.textContent = 'Processing...';
            }
            
            fetch(apiUrl(`/movies/${movieId}/upgrade`), {
                method: 'POST'
            })
            .then(response => response.json())
            .then(data => {
                if (data.success) {
                    showMessage('Quality profile upgraded successfully!', 'success');
                    
                    // Replace button with "Upgrading" label
                    if (buttonElement) {
                        const upgradingLabel = document.createElement('span');
                        upgradingLabel.className = 'upgrade-status';
                        upgradingLabel.style.cssText = 'color: #667eea; font-weight: 600; padding: 0.5rem;';
                        upgradingLabel.textContent = '⚡ Upgrading...';
                        buttonElement.parentNode.replaceChild(upgradingLabel, buttonElement);
                    }
                    
                    updateMovieStatuses();
                } else {
                    showMessage('Failed to upgrade: ' + (data.error || 'Unknown error'), 'error');
                    // Re-enable button on failure
                    if (buttonElement) {
                        buttonElement.disabled = false;
                        buttonElement.textContent = 'Upgrade to Ultra-HD';
                    }
                }
            })
            .catch(error => {
                showMessage('Error upgrading quality: ' + error.message, 'error');
                // Re-enable button on error
                if (buttonElement) {
                    buttonElement.disabled = false;
                    buttonElement.textContent = 'Upgrade to Ultra-HD';
                }
            });
        }
    };

    // ==========================================
    // Setup Page Functions
    // ==========================================

    // The stored Radarr API key never reaches the page (#136): the key field
    // renders empty, marked data-key-stored="true" when a key is stored. A
    // blank key then tells the server to use the stored one, which it does
    // only with the stored Radarr URL.
    function radarrKeyStored() {
        const field = document.getElementById('radarrApiKey');
        return !!field && field.dataset.keyStored === 'true';
    }

    // Show the connection test's outcome under the Test Connection button.
    // The box stays hidden until it has the `show` class, and each outcome
    // replaces the previous one, classes included. The text goes in as
    // textContent: a message from the server is shown, never parsed as HTML.
    function showTestResult(ok, text) {
        const box = document.getElementById('testResults');
        if (!box) return;
        const message = document.createElement('div');
        message.className = ok ? 'success-message' : 'error-message';
        message.textContent = text;
        box.replaceChildren(message);
        box.classList.remove('success', 'error');
        box.classList.add(ok ? 'success' : 'error', 'show');
    }

    // Bumped by every test and by every edit of the URL or key: an answer
    // to anything but the newest test of the current values is ignored, so
    // a slow success cannot show "Connected" for values it never tested.
    let connectionTestSeq = 0;

    window.testConnection = function() {
        const url = document.getElementById('radarrUrl').value;
        const apiKey = document.getElementById('radarrApiKey').value;
        
        if (!url || (!apiKey && !radarrKeyStored())) {
            showMessage('Please enter Radarr URL and API Key', 'error');
            return;
        }
        
        const testButton = document.getElementById('testButtonText');
        const testSpinner = document.getElementById('testButtonSpinner');
        
        if (testButton) testButton.textContent = 'Testing...';
        if (testSpinner) testSpinner.style.display = 'inline-block';
        
        const seq = ++connectionTestSeq;
        fetch(apiUrl('/config/test'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url, api_key: apiKey })
        })
        // An HTTP error is a failed test too. A JSON body (the 400 for a
        // blank key, FastAPI's 422) still gives the reason; a body that is
        // not JSON, such as a proxy's error page, leaves only the status.
        .then(response => response.json().then(
            data => (response.ok ? data : Object.assign({}, data, { success: false })),
            () => ({ success: false, message: `Unexpected answer from Boxarr (HTTP ${response.status})` })
        ))
        .then(data => {
            if (seq !== connectionTestSeq) return;
            if (testButton) testButton.textContent = 'Test Connection';
            if (testSpinner) testSpinner.style.display = 'none';
            
            if (data.success) {
                connectionTested = true;
                const saveBtn = document.getElementById('saveBtn');
                if (saveBtn) saveBtn.disabled = false;
                
                showTestResult(true, '✓ Connected successfully!');
                
                // Populate dropdowns
                if (data.root_folders) {
                    const rootFolder = document.getElementById('rootFolder');
                    if (rootFolder) {
                        const currentValue = rootFolder.value; // Preserve current selection
                        rootFolder.innerHTML = '<option value="">Select root folder...</option>';
                        data.root_folders.forEach(folder => {
                            const option = document.createElement('option');
                            option.value = folder.path;
                            option.textContent = folder.path;
                            if (folder.path === currentValue) option.selected = true;
                            rootFolder.appendChild(option);
                        });
                    }
                }
                
                if (data.profiles) {
                    const defaultProfile = document.getElementById('defaultProfile');
                    const upgradeProfile = document.getElementById('upgradeProfile');
                    
                    if (defaultProfile) {
                        const currentValue = defaultProfile.value; // Preserve current selection
                        defaultProfile.innerHTML = '<option value="">Select default quality...</option>';
                        data.profiles.forEach(profile => {
                            const option = document.createElement('option');
                            option.value = profile.name;
                            option.textContent = profile.name;
                            if (profile.name === currentValue) option.selected = true;
                            defaultProfile.appendChild(option);
                        });
                    }
                    
                    if (upgradeProfile) {
                        const currentValue = upgradeProfile.value; // Preserve current selection
                        upgradeProfile.innerHTML = '<option value="">Select upgrade quality...</option>';
                        data.profiles.forEach(profile => {
                            const option = document.createElement('option');
                            option.value = profile.name;
                            option.textContent = profile.name;
                            if (profile.name === currentValue) option.selected = true;
                            upgradeProfile.appendChild(option);
                        });
                    }
                }
                
                // Merge the tested instance's language vocabulary into the
                // picker - during first-run setup nothing is persisted yet, so
                // this is the only live source it has.
                mergeLanguageOptions(data.languages);

                // Show quality section
                const qualitySection = document.getElementById('qualitySection');
                if (qualitySection) qualitySection.classList.add('show');
            } else {
                connectionTested = false;
                const saveBtn = document.getElementById('saveBtn');
                if (saveBtn) saveBtn.disabled = true;
                
                showTestResult(false, `✗ ${describeFailure(data, 'Connection failed')}`);
            }
        })
        .catch(error => {
            if (seq !== connectionTestSeq) return;
            if (testButton) testButton.textContent = 'Test Connection';
            if (testSpinner) testSpinner.style.display = 'none';
            // A failed test, as in the branch above: Save waits for a new one.
            connectionTested = false;
            const saveBtn = document.getElementById('saveBtn');
            if (saveBtn) saveBtn.disabled = true;
            showTestResult(false, `✗ Connection error: ${error.message}`);
        });
    };

    window.saveConfiguration = function() {
        // Don't require connection test if we already have valid credentials
        const radarrUrl = document.getElementById('radarrUrl');
        const radarrApiKey = document.getElementById('radarrApiKey');
        
        if (!radarrUrl.value || (!radarrApiKey.value && !radarrKeyStored())) {
            showMessage('Please enter Radarr URL and API Key', 'error');
            return;
        }
        
        const form = document.getElementById('setupForm');
        if (!form.checkValidity()) {
            // reportValidity() cannot anchor its bubble on a control that is
            // not rendered, so say it out loud too: an abort the user cannot
            // see reads as a dead Save button. Announced rather than shown
            // directly, because checkValidity() above has already fired
            // `invalid` at every offending control - and the listener on that
            // event, which is the only one a browser-cancelled submit reaches,
            // has said it once already.
            form.reportValidity();
            announceInvalidField();
            return;
        }

        // 1 to 5 box office regions. The server rejects anything else with a
        // 422 that would discard every other edit, so stop here and say why.
        const regionProblem = regionSelectionProblem();
        if (regionProblem) {
            renderRegionStatus();
            showMessage(regionProblem, 'error');
            document.getElementById('boxOfficeRegionGroup')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
            return;
        }

        const formData = new FormData(form);
        const config = {};
        
        // Get scheduler settings from the dropdowns
        const schedulerDay = document.getElementById('schedulerDay');
        const schedulerTime = document.getElementById('schedulerTime');
        
        // URL base is now configured via environment variable only - don't save it
        // config.boxarr_url_base = document.getElementById('urlBase')?.value || '';
        
        // Handle checkboxes explicitly (unchecked ones don't appear in FormData)
        config.boxarr_scheduler_enabled = document.getElementById('schedulerEnabled')?.checked || false;
        config.boxarr_features_auto_add = document.getElementById('autoAdd')?.checked || false;
        config.boxarr_features_quality_upgrade = document.getElementById('qualityUpgrade')?.checked || false;
        // Auto-tag settings
        config.boxarr_features_auto_tag_enabled = document.getElementById('autoTagEnabled')?.checked || false;
        const autoTagInput = document.getElementById('autoTagText');
        config.boxarr_features_auto_tag_text = (autoTagInput && autoTagInput.value) ? autoTagInput.value : 'boxarr';
        // UI settings. Must be posted even when unchecked: the server carries an
        // omitted value over, so a missing false could never turn hiding back off.
        config.boxarr_ui_hide_ignored = document.getElementById('hideIgnored')?.checked || false;

        // Box office fetch limit
        config.boxarr_features_box_office_limit = parseInt(document.getElementById('boxOfficeLimit')?.value || '10');
        // Box office regions, as a list in selection order. Omitted while the
        // environment variable sets them: the server then carries the current
        // value over.
        if (regionPicker() && !regionPickerLocked()) {
            config.boxarr_features_box_office_region = regionSelection.slice();
        }
        // Posted even when unchecked, like hideIgnored above. Locked by its
        // environment variable, it is left out like the regions.
        const streamingHits = document.getElementById('streamingHits');
        if (streamingHits && !streamingHits.disabled) {
            config.boxarr_features_streaming_hits = streamingHits.checked;
        }
        // Handle new auto-add advanced options
        config.boxarr_features_auto_add_limit = parseInt(document.getElementById('autoAddLimit')?.value || '10');
        config.boxarr_features_auto_add_genre_filter_enabled = document.getElementById('genreFilterEnabled')?.checked || false;
        config.boxarr_features_auto_add_genre_filter_mode = document.querySelector('input[name="boxarr_features_auto_add_genre_filter_mode"]:checked')?.value || 'blacklist';
        config.boxarr_features_auto_add_rating_filter_enabled = document.getElementById('ratingFilterEnabled')?.checked || false;
        config.boxarr_features_auto_add_ignore_rereleases = document.getElementById('ignoreRereleasesEnabled')?.checked || false;
        // Minimum weekend gross (USD). Read explicitly: the FormData sweep
        // below skips every boxarr_features_* key, and FormData drops the
        // input entirely while its section is collapsed (it is disabled then),
        // so this read is the only writer. A disabled-and-empty field posts 0.
        // Only a valid amount is posted. Disabling the input exempts it from
        // form.checkValidity() but does NOT clear it, so a leftover the server
        // would reject (a negative amount, or one above its bound) is still
        // sitting in .value - posting it turns the whole save into a 422 and
        // discards every other edit, with the offending control collapsed out
        // of sight. Omitting the key instead lands on the server's carry-over
        // branch, which keeps the stored threshold.
        config.boxarr_features_auto_add_min_gross_enabled = document.getElementById('minGrossEnabled')?.checked || false;
        const minGrossInput = document.getElementById('minGrossValue');
        if (!minGrossInput || minGrossInput.validity.valid) {
            config.boxarr_features_auto_add_min_gross = parseFloat(minGrossInput?.value || '0') || 0;
        }

        // Collect genre checkboxes: the visible mode's list comes from the
        // checkboxes, the hidden one from state so saving can't wipe it.
        const genreLists = collectFilterLists('genre', config.boxarr_features_auto_add_genre_filter_mode);
        config.boxarr_features_auto_add_genre_whitelist = genreLists.whitelist;
        config.boxarr_features_auto_add_genre_blacklist = genreLists.blacklist;
        
        // Collect rating checkboxes
        const ratingWhitelist = [];
        document.querySelectorAll('[name^="rating_"]').forEach(checkbox => {
            if (checkbox.checked) {
                ratingWhitelist.push(checkbox.value);
            }
        });
        config.boxarr_features_auto_add_rating_whitelist = ratingWhitelist;

        // Language filter settings
        config.boxarr_features_auto_add_language_filter_enabled = document.getElementById('languageFilterEnabled')?.checked || false;
        config.boxarr_features_auto_add_language_filter_mode = document.querySelector('input[name="boxarr_features_auto_add_language_filter_mode"]:checked')?.value || 'whitelist';

        // Same for languages: both lists are always posted, so the mode that
        // is not on screen keeps its selections.
        const languageLists = collectFilterLists('language', config.boxarr_features_auto_add_language_filter_mode);
        config.boxarr_features_auto_add_language_whitelist = languageLists.whitelist;
        config.boxarr_features_auto_add_language_blacklist = languageLists.blacklist;

        // Handle other form fields
        for (let [key, value] of formData.entries()) {
            if (!key.startsWith('boxarr_features_') && !key.startsWith('genre_') && !key.startsWith('rating_') && !key.startsWith('language_')) {
                config[key] = value;
            }
        }
        
        // Collect root folder mappings only if modified
        if (rootFolderMappingModified) {
            const rootFolderMappingEnabled = document.getElementById('rootFolderMappingEnabled')?.checked || false;
            if (rootFolderMappingEnabled) {
                const mappings = collectRootFolderMappings();
                
                config.radarr_root_folder_config = {
                    enabled: true,
                    mappings: mappings
                };
            } else {
                config.radarr_root_folder_config = {
                    enabled: false,
                    mappings: []
                };
            }
        }
        // If not modified, don't include radarr_root_folder_config in the payload
        
        // Convert scheduler day and time to cron format
        if (schedulerDay && schedulerTime) {
            // APScheduler uses different day numbering than standard cron:
            // APScheduler: Monday=0, Tuesday=1, ..., Saturday=5, Sunday=6
            // HTML form uses: Sunday=0, Monday=1, ..., Saturday=6
            // We need to convert from HTML form values to APScheduler values
            const dayMapping = {
                '0': '6', // Sunday: 0 -> 6
                '1': '0', // Monday: 1 -> 0
                '2': '1', // Tuesday: 2 -> 1
                '3': '2', // Wednesday: 3 -> 2
                '4': '3', // Thursday: 4 -> 3
                '5': '4', // Friday: 5 -> 4
                '6': '5'  // Saturday: 6 -> 5
            };
            const apschedulerDay = dayMapping[schedulerDay.value] || schedulerDay.value;
            const cronString = `0 ${schedulerTime.value} * * ${apschedulerDay}`;
            config.boxarr_scheduler_cron = cronString;
        } else {
            // Fallback for a page without the day and time selects: Tuesday
            // at 11 PM (APScheduler day 1). Not the default schedule, which
            // is "0 23 * * 2", Wednesday at 11 PM.
            config.boxarr_scheduler_cron = "0 23 * * 1";
        }
        
        showMessage('Saving configuration...', 'info');
        
        fetch(apiUrl('/config/save'), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(config)
        })
        .then(response => response.json())
        .then(data => {
            if (data.success) {
                if (data.warning) {
                    // Saved, but the running scheduler did not take the new
                    // schedule (#137). An alert, so it is read before the
                    // redirect below leaves the page.
                    alert(data.warning);
                }
                showMessage('✓ Configuration saved successfully! Redirecting...', 'success');
                setTimeout(() => {
                    window.location.href = makeUrl('/dashboard');
                }, 1500);
            } else {
                showMessage('Failed to save: ' + describeFailure(data), 'error');
            }
        })
        .catch(error => {
            showMessage('Error saving configuration: ' + error.message, 'error');
        });
    };

    window.toggleScheduler = function() {
        const checkbox = document.getElementById('schedulerEnabled');
        const controls = document.querySelector('.scheduler-controls');
        if (controls) {
            controls.classList.toggle('active', checkbox.checked);
        }
    };

    // ==========================================
    // Setup Page Helper Functions
    // ==========================================
    
    // One notice per validation pass: `invalid` fires once per offending
    // control, and toasts are stacked at a fixed position, so three invalid
    // fields would print the same sentence on top of itself three times.
    let invalidFieldAnnounced = false;
    function announceInvalidField() {
        if (invalidFieldAnnounced) return;
        invalidFieldAnnounced = true;
        setTimeout(() => { invalidFieldAnnounced = false; }, 0);
        showMessage('Please correct the invalid field before saving', 'error');
    }

    // The save and test endpoints report a refusal in `message` and FastAPI
    // reports a rejected payload in `detail`; neither is `error`, so every
    // failure used to reach the user as the unhelpful "Unknown error".
    function describeFailure(data, fallback = 'Unknown error') {
        if (!data) return fallback;
        if (data.error) return data.error;
        if (data.message) return data.message;
        if (typeof data.detail === 'string') return data.detail;
        if (Array.isArray(data.detail) && data.detail.length) {
            return data.detail
                .map(d => `${(d.loc || []).slice(-1)[0] || 'field'}: ${d.msg}`)
                .join('; ');
        }
        return fallback;
    }

    function resetConnectionTest() {
        // A test still in flight tested the old values: drop its answer.
        connectionTestSeq++;
        const testButton = document.getElementById('testButtonText');
        if (testButton) testButton.textContent = 'Test Connection';
        const testSpinner = document.getElementById('testButtonSpinner');
        if (testSpinner) testSpinner.style.display = 'none';
        connectionTested = false;
        const saveBtn = document.getElementById('saveBtn');
        if (saveBtn) saveBtn.disabled = true;
        const qualitySection = document.getElementById('qualitySection');
        if (qualitySection) qualitySection.classList.remove('show');
        const testResults = document.getElementById('testResults');
        if (testResults) testResults.classList.remove('show');
    }

    // ==========================================
    // Initialize on DOM Load
    // ==========================================

    document.addEventListener('DOMContentLoaded', function() {
        // The login page polls nothing and asks nothing that needs a sign-in
        // (a check-update request there would only answer 401).
        if (boxarrIsLoginPage()) return;

        // Check connection status
        checkConnection();
        const connectionInterval = setInterval(checkConnection, 30000);

        // A sign-in that ran out stops the pollers (the banner says why).
        document.addEventListener('boxarr:session-expired', function() {
            clearInterval(connectionInterval);
            if (statusCheckInterval) clearInterval(statusCheckInterval);
        });
        
        // Check for updates (only once on page load)
        checkForUpdates();
        
        // Initialize page-specific features
        const path = getPathWithoutBase();
        
        if (path.includes('W') && !isCurrentPath('/dashboard')) {
            // Weekly page - start status updates
            updateMovieStatuses();
            // More frequent updates initially (every 5 seconds for first minute)
            let updateCount = 0;
            statusCheckInterval = setInterval(() => {
                updateMovieStatuses();
                updateCount++;
                // After 12 updates (1 minute), switch to 30 second intervals
                if (updateCount >= 12) {
                    clearInterval(statusCheckInterval);
                    statusCheckInterval = setInterval(updateMovieStatuses, 30000);
                }
            }, 5000);
        }

        // Overview page - hydrate Radarr statuses once after load
        if (isCurrentPath('/overview')) {
            updateMovieStatuses();
        }
        
        // Settings → Security (#151): its own form and Save. Wherever
        // setup.html is served; a page without the section is left alone.
        boxarrInitSecurity();

        // Setup page specific initialization
        if (isCurrentPath('/setup')) {
            // Rehydrate root-folder mapping UI from server state
            loadAvailableRootFolders();
            fetch(apiUrl('/config/root-folders'))
                .then(r => r.json())
                .then(data => {
                    const cfg = data?.config || { enabled: false, mappings: [] };
                    originalRootFolderConfig = cfg;
                    const checkbox = document.getElementById('rootFolderMappingEnabled');
                    if (checkbox) {
                        checkbox.checked = !!cfg.enabled;
                        const controls = document.getElementById('rootFolderMappingControls');
                        if (controls) controls.style.display = checkbox.checked ? 'block' : 'none';
                    }
                    // Build client list from server mappings
                    rootFolderMappings = (cfg.mappings || []).map(m => ({
                        id: ++mappingIdCounter,
                        genres: m.genres || [],
                        root_folder: m.root_folder,
                        priority: parseInt(m.priority || 0)
                    }));
                    renderMappingsList();
                    rootFolderMappingModified = false; // freshly loaded state
                })
                .catch(() => { /* ignore */ });
            const radarrUrl = document.getElementById('radarrUrl');
            const radarrApiKey = document.getElementById('radarrApiKey');
            const saveBtn = document.getElementById('saveBtn');
            const setupForm = document.getElementById('setupForm');
            
            // Add form submit handler
            if (setupForm) {
                setupForm.addEventListener('submit', function(e) {
                    e.preventDefault();
                    saveConfiguration();
                });
                // The browser validates the form BEFORE it fires `submit`, and
                // cancels the submit when something is invalid - so the guard
                // inside saveConfiguration() never runs on that path, and a
                // control the bubble cannot be anchored on (one that is not
                // rendered) leaves nothing behind but a console line. `invalid`
                // does fire there, so that is where the notice belongs. It does
                // not bubble, hence the capture phase.
                setupForm.addEventListener('invalid', announceInvalidField, true);
            }
            
            // Add listeners to reset connection test when credentials change
            if (radarrUrl) radarrUrl.addEventListener('input', resetConnectionTest);
            if (radarrApiKey) radarrApiKey.addEventListener('input', resetConnectionTest);
            
            // Check if already configured and auto-test
            if (radarrUrl && radarrApiKey && saveBtn) {
                const url = radarrUrl.value;
                
                // A stored key means a pre-configured setup. The key field is
                // empty, and the test posts it blank with the stored URL.
                if (url && radarrKeyStored()) {
                    // For editing existing config, enable save button but still test to get profiles
                    connectionTested = true;
                    saveBtn.disabled = false;
                    
                    // Auto-test to refresh quality profiles
                    setTimeout(() => {
                        window.testConnection();
                    }, 500);
                } else {
                    // New setup - disable save button until tested
                    saveBtn.disabled = true;
                }
            }

            // Auto-add filter pickers: seed genre/language state from the
            // server-rendered attributes, then wire the language search and
            // the region suggestion chips.
            initFilterSelections('genre');
            initFilterSelections('language');

            const languageSearch = document.getElementById('languageSearch');
            if (languageSearch) {
                languageSearch.addEventListener('input', filterLanguageOptions);
                languageSearch.addEventListener('keydown', function(e) {
                    // Enter in the search box would implicitly submit the form,
                    // saving the whole configuration mid-search.
                    if (e.key === 'Enter') e.preventDefault();
                });
            }

            const languageSuggestions = document.getElementById('languageSuggestions');
            if (languageSuggestions) {
                languageSuggestions.addEventListener('click', function(e) {
                    const button = e.target.closest('[data-suggested-language]');
                    if (button) addSuggestedLanguage(button.dataset.suggestedLanguage);
                });
            }

            // Region picker: its delegated change listener also redraws the
            // language suggestion chips for the new selection.
            initRegionPicker();

            // Top up the bundled vocabulary with this Radarr's own languages.
            if (document.getElementById('languageOptions')) {
                fetch(apiUrl('/config/languages'))
                    .then(r => r.json())
                    .then(data => mergeLanguageOptions(data?.languages))
                    .catch(() => { /* bundled list is already rendered */ });
            }

            // Initialize minimum availability toggle state and handler
            try {
                toggleMinimumAvailability();
                const minAvailCheckbox = document.getElementById('minAvailabilityEnabled');
                if (minAvailCheckbox) {
                    minAvailCheckbox.addEventListener('change', toggleMinimumAvailability);
                }
            } catch (_) { /* ignore */ }
        }
        
        // Add CSS animations if not present
        if (!document.getElementById('boxarrAnimations')) {
            const style = document.createElement('style');
            style.id = 'boxarrAnimations';
            style.textContent = `
                @keyframes slideIn {
                    from { transform: translateX(100%); opacity: 0; }
                    to { transform: translateX(0); opacity: 1; }
                }
                @keyframes slideOut {
                    from { transform: translateX(0); opacity: 1; }
                    to { transform: translateX(100%); opacity: 0; }
                }
                @keyframes spin {
                    from { transform: rotate(0deg); }
                    to { transform: rotate(360deg); }
                }
            `;
            document.head.appendChild(style);
        }
        
        // Handle Escape key for modals
        document.addEventListener('keydown', function(e) {
            if (e.key === 'Escape' && isModalOpen) {
                const modals = document.querySelectorAll('.modal.show');
                modals.forEach(modal => modal.classList.remove('show'));
                isModalOpen = false;
            }
        });
    });

    // Cleanup on page unload
    window.addEventListener('beforeunload', function() {
        if (statusCheckInterval) {
            clearInterval(statusCheckInterval);
        }
    });

    // Initialize scheduler debug on page load if present
    if (document.getElementById('schedulerDebugContent')) {
        refreshSchedulerStatus();
    }

    // Advanced Settings toggler
    window.toggleAdvancedSettings = function () {
        const content = document.getElementById('advancedSettingsContent');
        const chevron = document.getElementById('advancedSettingsChevron');
        if (!content || !chevron) return;
        const open = content.style.display !== 'none';
        content.style.display = open ? 'none' : 'block';
        chevron.textContent = open ? '▸' : '▾';
    };

    // Refresh root folders near the mapping select
    window.refreshRootFolders = function () {
        loadAvailableRootFolders(true);
    };

    window.refreshStoredMovieStatuses = async function (buttonEl) {
        if (!buttonEl) return;

        const labelEl = buttonEl.querySelector('.btn-label');

        const resetBtn = () => {
            buttonEl.disabled = false;
            buttonEl.classList.remove('loading');
            if (labelEl) labelEl.textContent = 'Refresh Radarr Status';
        };

        // Enter loading state
        buttonEl.disabled = true;
        buttonEl.classList.add('loading');
        if (labelEl) labelEl.textContent = 'Fetching from Radarr…';

        let pollInterval = null;
        let pollFailures = 0;
        const MAX_POLL_FAILURES = 5;
        const MAX_POLL_MS = 10 * 60 * 1000; // 10-minute safety timeout
        const pollStart = Date.now();

        const stopPolling = () => {
            if (pollInterval) { clearInterval(pollInterval); pollInterval = null; }
        };
        document.addEventListener('boxarr:session-expired', stopPolling);

        try {
            const res = await fetch(apiUrl('/movies/refresh-stored-status'), { method: 'POST' });
            const data = await res.json();
            if (!res.ok || !data.success) {
                throw new Error(data.detail || data.message || 'Failed to start refresh');
            }

            pollInterval = setInterval(async () => {
                if (Date.now() - pollStart > MAX_POLL_MS) {
                    stopPolling();
                    resetBtn();
                    showMessage('Refresh is taking too long. It may still be running in the background.', 'error');
                    return;
                }

                try {
                    const pr = await fetch(apiUrl('/movies/refresh-stored-status/progress'), {
                        headers: { [BOXARR_BACKGROUND_HEADER]: '1' }
                    });
                    if (!pr.ok) {
                        if (++pollFailures >= MAX_POLL_FAILURES) {
                            stopPolling();
                            resetBtn();
                            showMessage('Lost connection to refresh progress. The job may still be running.', 'error');
                        }
                        return;
                    }
                    pollFailures = 0;
                    const p = await pr.json();

                    if (p.error) {
                        stopPolling();
                        resetBtn();
                        showMessage('Refresh failed: ' + p.error, 'error');
                        return;
                    }

                    if (p.complete) {
                        stopPolling();
                        showMessage(
                            `Refreshed ${p.refreshed || 0} movies across ${p.updated || 0} weeks`,
                            'success'
                        );
                        resetBtn();
                        setTimeout(() => { window.location.href = window.location.href; }, 1500);
                    }
                } catch (pollErr) {
                    console.warn('Refresh poll error:', pollErr);
                    if (++pollFailures >= MAX_POLL_FAILURES) {
                        stopPolling();
                        resetBtn();
                        showMessage('Lost connection to refresh progress. The job may still be running.', 'error');
                    }
                }
            }, 500);

        } catch (error) {
            stopPolling();
            resetBtn();
            showMessage('Failed to start refresh: ' + error.message, 'error');
        }
    };

    // Toggle ignore status for a movie
    window.toggleIgnore = async function (tmdbId, title, buttonEl) {
        if (!tmdbId) return;

        const card = buttonEl.closest('.movie-card');
        const isCurrentlyIgnored = window.IGNORED_TMDB_IDS && window.IGNORED_TMDB_IDS.has(tmdbId);

        buttonEl.disabled = true;
        const origText = buttonEl.textContent;
        buttonEl.textContent = isCurrentlyIgnored ? 'Unignoring...' : 'Ignoring...';

        try {
            let response;
            if (isCurrentlyIgnored) {
                response = await fetch(apiUrl('/movies/ignore/' + tmdbId), {
                    method: 'DELETE'
                });
            } else {
                response = await fetch(apiUrl('/movies/ignore'), {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ tmdb_id: tmdbId, title: title })
                });
            }

            const data = await response.json();
            if (!response.ok || !data.success) {
                throw new Error(data.detail || data.message || 'Failed');
            }

            // Update local state
            const ignoreBtn = card.querySelector('.ignore-btn');
            const unignoreBtn = card.querySelector('.unignore-btn');
            const addBtn = card.querySelector('.add-to-radarr');
            const upgradeBtn = card.querySelector('.upgrade');

            if (isCurrentlyIgnored) {
                // Unignoring
                window.IGNORED_TMDB_IDS.delete(tmdbId);
                card.classList.remove('ignored', 'ignored-hidden');
                const badge = card.querySelector('.ignored-badge');
                if (badge) badge.remove();
                // Show ignore btn + action buttons, hide unignore btn
                if (ignoreBtn) ignoreBtn.style.display = '';
                if (unignoreBtn) unignoreBtn.style.display = 'none';
                if (addBtn) addBtn.style.display = '';
                if (upgradeBtn) upgradeBtn.style.display = '';
            } else {
                // Ignoring
                window.IGNORED_TMDB_IDS.add(tmdbId);
                card.classList.add('ignored');
                // With "hide ignored movies" on, the card leaves the grid right
                // away instead of lingering dimmed until the next page load.
                // Pages that deliberately list ignored movies leave the flag off.
                if (window.HIDE_IGNORED) {
                    card.classList.add('ignored-hidden');
                }
                if (!card.querySelector('.ignored-badge')) {
                    const badge = document.createElement('div');
                    badge.className = 'ignored-badge';
                    badge.textContent = 'Ignored';
                    card.appendChild(badge);
                }
                // Show unignore btn, hide ignore btn + action buttons
                if (ignoreBtn) ignoreBtn.style.display = 'none';
                if (unignoreBtn) unignoreBtn.style.display = '';
                if (addBtn) addBtn.style.display = 'none';
                if (upgradeBtn) upgradeBtn.style.display = 'none';
            }

            // Let the page re-sync anything derived from the ignore list
            // (the weekly page's reveal toggle and header counts).
            if (typeof window.onIgnoredVisibilityChange === 'function') {
                window.onIgnoredVisibilityChange();
            }
        } catch (err) {
            buttonEl.textContent = origText;
            showMessage('Error: ' + err.message, 'error');
        } finally {
            buttonEl.disabled = false;
        }
    };

})();
