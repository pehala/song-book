// The header, the notices and the QR dialog, shared by the reader and by the pages the server renders
import {html, useCallback, useEffect, useMemo, useRef, useState} from "./vendor/preact-htm.module.js";
import {LANGUAGES, formatAgo, translator} from "./i18n.js";
import {useOptions} from "./options.js";
import QrCode from "./vendor/qr.mjs";
import {csrfToken, deleteSongs, fetchMe} from "./store.js";

// How often the age of the last sync is redrawn, in ms
export const SYNC_REFRESH = 30000;

// The current time in ms, renewed every `interval` ms
export function useNow(interval) {
    const [now, setNow] = useState(Date.now());
    useEffect(() => {
        const timer = setInterval(() => setNow(Date.now()), interval);
        return () => clearInterval(timer);
    }, [interval]);
    return now;
}

function SyncedAgo({at, lang, _}) {
    const now = useNow(SYNC_REFRESH);
    return html`<small class="sb-note">${_("Last synced {time}").replace("{time}", formatAgo(at, now, lang, _))}</small>`;
}

export function Icon({name}) {
    return html`<svg class="sb-i" aria-hidden="true"><use href=${"#i-" + name} /></svg>`;
}

// Closes the open dropdowns, for example when the reader moves to another page
export function closeDropdowns() {
    document.dispatchEvent(new Event("sb-close-dropdowns"));
}

export function Link({to, onNavigate, children, ...props}) {
    const click = event => {
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
            return;
        }
        event.preventDefault();
        onNavigate(to);
    };
    return html`<a href=${to} onClick=${click} ...${props}>${children}</a>`;
}

let panels = 0;

// A button that shows and hides the panel under it: in the burger menu the panel unfolds in place, in the bar it floats
// under the button. It closes on Escape, on a click elsewhere (another dropdown opening included) and on
// closeDropdowns().
function Dropdown({label, children}) {
    const [id] = useState(() => `sb-panel-${++panels}`);
    const [open, setOpen] = useState(false);
    const root = useRef(null);
    useEffect(() => {
        const close = () => setOpen(false);
        const click = event => root.current.contains(event.target) || close();
        const key = event => {
            if (event.key === "Escape") {
                close();
                if (root.current.contains(document.activeElement)) {
                    root.current.querySelector(".sb-dd-trigger").focus();
                }
            }
        };
        document.addEventListener("sb-close-dropdowns", close);
        document.addEventListener("click", click);
        document.addEventListener("keydown", key);
        return () => {
            document.removeEventListener("sb-close-dropdowns", close);
            document.removeEventListener("click", click);
            document.removeEventListener("keydown", key);
        };
    }, []);
    return html`
        <div class="sb-dd" ref=${root}>
            <button type="button" class="sb-dd-trigger" aria-expanded=${open} aria-controls=${id} onClick=${() => setOpen(!open)}>${label}</button>
            <div id=${id} class="sb-panel" hidden=${!open}>${children}</div>
        </div>`;
}

// Installs the reader as an app, or null while the browser offers no way to or the reader already runs as the
// installed app: navigator.install() where it exists, otherwise the prompt Chromium hands over in
// beforeinstallprompt, which can be shown once
function useInstall(toast, _) {
    const [offer, setOffer] = useState(null);
    const [installed, setInstalled] = useState(() => matchMedia("(display-mode: standalone)").matches);
    useEffect(() => {
        const offered = event => {
            event.preventDefault();
            setOffer(event);
        };
        const done = () => setInstalled(true);
        addEventListener("beforeinstallprompt", offered);
        addEventListener("appinstalled", done);
        return () => {
            removeEventListener("beforeinstallprompt", offered);
            removeEventListener("appinstalled", done);
        };
    }, []);
    const native = typeof navigator.install === "function";
    if (installed || !(native || offer)) {
        return null;
    }
    // called from the click itself, which the browser requires
    return async () => {
        try {
            if (native) {
                await navigator.install();
                setInstalled(true);
                return;
            }
            setOffer(null);
            await offer.prompt();
        } catch (error) {
            if (error.name !== "AbortError") {
                toast(_("The app could not be installed"), null, "error");
            }
        }
    };
}

// `server` pages are rendered by Django: their language is changed by the server, and leaving is a page load
export function useSiteHeader({boot, initialMe = null, server = false}) {
    const urls = boot.urls;
    const options = useOptions({server});
    const _ = useMemo(() => translator(options.lang, boot.i18n), [options.lang]);
    const [me, setMe] = useState(initialMe);
    // Answering /api/me sets the CSRF cookie, so the header's POSTs wait for it
    const [meLoaded] = useState(() => (initialMe ? Promise.resolve(initialMe) : fetchMe(urls.me)));
    const [toasts, setToasts] = useState([]);
    const [qr, setQr] = useState(null);

    const dismiss = useCallback(id => setToasts(current => current.filter(item => item.id !== id)), []);
    const toast = useCallback((text, action = null, level = "info") => {
        const id = Math.random();
        setToasts(current => [...current, {id, text, action, level}]);
        return id;
    }, []);

    useEffect(() => {
        if (initialMe) {
            return;
        }
        meLoaded.then(current => {
            setMe(current);
            current.messages.forEach(message => {
                const id = toast(message.text, null, message.level);
                setTimeout(() => dismiss(id), 6000);
            });
        });
    }, []);

    const setLang = useCallback(
        async code => {
            options.setLang(code);
            try {
                localStorage.setItem("lang", code);
            } catch {
                // the choice lasts until the page is closed
            }
            const body = new URLSearchParams({language: code, next: location.pathname});
            await meLoaded;
            try {
                await fetch(urls.setlang, {method: "POST", body, headers: {"X-CSRFToken": csrfToken()}, redirect: "manual"});
            } catch {
                // offline: the reader still speaks the language
            }
            if (server) {
                location.reload();
            }
        },
        [options.setLang, server]
    );

    const logout = useCallback(async () => {
        await meLoaded;
        try {
            await fetch(urls.logout, {method: "POST", headers: {"X-CSRFToken": csrfToken()}, redirect: "manual"});
        } catch {
            toast(_("Signing out failed"), null, "error");
            return;
        }
        await deleteSongs(urls.songs);
        if (server) {
            location.assign(boot.index);
        } else {
            location.reload();
        }
    }, [server, _, toast]);

    const showQr = useCallback(() => {
        const dark = document.documentElement.dataset.bsTheme === "dark";
        const src = QrCode.render("svg-uri", QrCode.generate(location.href), {
            color: dark ? "white" : "currentColor",
            moduleRound: 1.0,
            finderRound: 0.5,
            module_size: 1,
        });
        setQr({src, url: location.href});
    }, []);

    // only the reader links the manifest, so only it can be installed
    const install = useInstall(toast, _);
    return {
        boot,
        server,
        _,
        me,
        options: {...options, setLang},
        toasts,
        toast,
        dismiss,
        logout,
        showQr,
        qr,
        setQr,
        install: server ? null : install,
    };
}

function Header({site, navigate, onReload, syncedAt}) {
    const {boot, _, me, options, server, showQr, logout, install} = site;
    const urls = boot.urls;
    const [menuOpen, setMenuOpen] = useState(false);
    const go = to => {
        setMenuOpen(false);
        navigate(to);
    };
    const current = path => (path === location.pathname ? "page" : null);
    return html`
        <header class="sb-bar">
            <${Link} class="sb-brand" to=${boot.index} onNavigate=${go}>
                ${boot.icon && html`<img src=${boot.icon} alt="" />`}${boot.name}
            <//>
            <button class="sb-btn sb-burger" aria-label=${_("Menu")} aria-expanded=${menuOpen} onClick=${() => setMenuOpen(!menuOpen)}><${Icon} name="menu" /></button>
            <nav class=${"sb-menu" + (menuOpen ? " open" : "")}>
                <${Dropdown} label=${_("Categories")}>
                    ${boot.all_songs && html`<${Link} to=${urls.all} onNavigate=${go} aria-current=${current(urls.all)}>${_("All songs")}<//>`}
                    ${boot.categories.map(
                        category => html`<${Link} key=${category.slug} to=${urls.categories + category.slug} onNavigate=${go} aria-current=${current(urls.categories + category.slug)}>${category.name}<//>`
                    )}
                <//>
                ${boot.pdfs.length > 0 && html`<${Dropdown} label=${_("PDF")}>${boot.pdfs.map(file => html`<a key=${file.url} href=${file.url}>${file.name}</a>`)}<//>`}
                ${boot.links.length > 0 && html`<${Dropdown} label=${_("See also")}>${boot.links.map(link => html`<a key=${link.url} href=${link.url} target="_blank" rel="noopener">${link.name}</a>`)}<//>`}
                <span class="sb-gap"></span>
                ${me?.localadmin && html`
                    <${Dropdown} label=${_("Songs")}>
                        <a href=${urls.add}>${_("Add song")}</a>
                        <a href=${urls.categories}>${_("Categories")}</a>
                    <//>
                    <${Dropdown} label=${_("Files")}>
                        <a href=${urls.files}>${_("Generated files")}</a>
                        <a href=${urls.templates}>${_("Templates")}</a>
                    <//>
                    <${Dropdown} label=${_("Admin")}>
                        <a href=${urls.analytics}>${_("Analytics")}</a>
                        <a href=${urls.tenant}>${_("Edit songbook")}</a>
                        ${me.superuser && html`<a href=${urls.admin}>${_("Django admin")}</a>`}
                    <//>`}
                <${Dropdown} label=${_("Options")}>
                    <label>
                        ${_("Language")}
                        <select value=${options.lang} onChange=${event => options.setLang(event.target.value)}>
                            ${LANGUAGES.map(([code, name]) => html`<option key=${code} value=${code}>${name}</option>`)}
                        </select>
                    </label>
                    <div class="sb-row" role="group" aria-label=${_("Theme")}>
                        ${[["light", "sun", _("Light")], ["dark", "moon", _("Dark")], ["auto", "auto", _("Auto")]].map(
                            ([name, icon, label]) => html`<button key=${name} class="sb-btn" title=${label} aria-label=${label} aria-pressed=${options.theme === name} onClick=${() => options.setTheme(name)}><${Icon} name=${icon} /></button>`
                        )}
                    </div>
                    ${!server && html`
                        <label>
                            ${_("Columns")}
                            <input type="number" min="1" max="9" value=${options.columns} onInput=${event => options.setColumns(Math.max(1, parseInt(event.target.value, 10) || 1))} />
                        </label>
                        <label>${_("Hide chords")}<input type="checkbox" checked=${options.hideChords} onChange=${event => options.setHideChords(event.target.checked)} /></label>
                        <label>
                            ${_("Prevent sleep")}
                            <input type="checkbox" checked=${options.preventSleep} disabled=${!("wakeLock" in navigator)} onChange=${event => options.setPreventSleep(event.target.checked)} />
                        </label>
                        ${onReload && html`<button class="sb-btn" onClick=${onReload}>${_("Reload songs")}</button>${syncedAt && html`<${SyncedAgo} at=${syncedAt} lang=${options.lang} _=${_} />`}`}
                        ${install && html`<button class="sb-btn" onClick=${install}>${_("Install app")}</button>`}`}
                    <div class="sb-sep"></div>
                    <div class="sb-meta"><span>${_("Version")}</span><span>${boot.version}</span></div>
                    <div class="sb-meta"><span>${_("Git")}</span><span>${boot.rev}</span></div>
                <//>
                ${me?.auth
                    ? html`
                        <${Dropdown} label=${_("Account")}>
                            <span>${_("Logged in as")} <b>${me.username}</b></span>
                            <a href=${urls.password}>${_("Change password")}</a>
                            <button class="sb-link" onClick=${logout}>${_("Log out")}</button>
                        <//>`
                    : html`<a class=${"sb-item" + (me ? "" : " sb-pending")} aria-hidden=${me ? null : "true"} tabindex=${me ? null : "-1"}
                               href=${urls.login + "?next=" + encodeURIComponent(location.pathname)}><${Icon} name="login" /> ${_("Log in")}</a>`}
                <button class="sb-item" title=${_("QR code")} onClick=${showQr}><${Icon} name="qr" /> <span class="sb-narrow">${_("QR code")}</span></button>
            </nav>
        </header>`;
}

function Toasts({site}) {
    const {_, toasts, dismiss} = site;
    return html`
        <div class="sb-toasts" role="status">
            ${toasts.map(
                toast => html`
                    <div class=${"sb-toast sb-toast-" + toast.level} key=${toast.id}>
                        <span>${toast.text}</span>
                        ${toast.action && html`<button class="sb-btn" onClick=${toast.action.run}>${toast.action.label}</button>`}
                        <button class="sb-btn" aria-label=${_("Close")} onClick=${() => dismiss(toast.id)}>×</button>
                    </div>`
            )}
        </div>`;
}

function QrDialog({site}) {
    const {_, qr, setQr} = site;
    const dialog = useRef(null);
    useEffect(() => {
        if (qr && !dialog.current.open) {
            dialog.current.showModal();
        }
    }, [qr]);
    return html`
        <dialog class="sb-dialog" ref=${dialog} onClose=${() => setQr(null)}>
            <h2>${_("QR code")}</h2>
            ${qr && html`<img src=${qr.src} alt=${_("QR code")} /><p><a href=${qr.url}>${qr.url}</a></p>`}
            <form method="dialog"><button class="sb-btn">${_("Close")}</button></form>
        </dialog>`;
}

export function SiteHeader({site, navigate, onReload, syncedAt}) {
    return html`<${Header} site=${site} navigate=${navigate} onReload=${onReload} syncedAt=${syncedAt} /><${Toasts} site=${site} /><${QrDialog} site=${site} />`;
}
