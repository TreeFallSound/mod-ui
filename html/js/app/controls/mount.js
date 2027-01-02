// SPDX-FileCopyrightText: 2026 pi-Stomp
// SPDX-License-Identifier: AGPL-3.0-or-later
// @ts-check

/**
 * The Controls page: what each footswitch, knob and pedal does.
 * The legacy code starts the island with `mount`. This is the only seam.
 * @module
 */

import * as api from './api.js'
import * as legacy from './legacy.js'
import * as model from './model.js'
import * as view from './view.js'
import { h } from './dom.js'

const FILE_KEY = 'controls.showFile'
const RETRY_MS = 3000

function addStylesheet() {
    if (document.querySelector('link[data-controls]')) {
        return
    }
    const link = document.createElement('link')
    link.rel = 'stylesheet'
    link.href = new URL('./controls.css', import.meta.url).href
    link.setAttribute('data-controls', '1')
    document.head.appendChild(link)
}

/** Storage can be refused. The page works without it. */
function readShowFile() {
    try {
        return window.localStorage.getItem(FILE_KEY) === '1'
    } catch (e) {
        return false
    }
}

/** @param {boolean} on */
function writeShowFile(on) {
    try {
        window.localStorage.setItem(FILE_KEY, on ? '1' : '0')
    } catch (e) { /* see readShowFile */ }
}

/** @param {unknown} e */
function message(e) {
    return e instanceof Error ? e.message : String(e)
}

/**
 * @param {HTMLElement} root An empty element.
 * @returns {{ open: () => Promise<void>, close: () => void, changed: (where: string) => void }}
 */
export function mount(root) {
    addStylesheet()

    /** @type {import('./view.js').State} */
    let state = {
        bundle: '', boards: [], counts: {}, reply: null, names: {}, loaded: '',
        showFile: readShowFile(), added: [], error: '',
    }
    let isOpen = false
    let saving = false
    // An answer that comes back to a later number belongs to a page no longer shown.
    let generation = 0
    /** @type {ReturnType<typeof setTimeout>|undefined} */
    let retry

    /** @param {Partial<import('./view.js').State>} patch */
    function update(patch) {
        state = Object.assign({}, state, patch)
        draw()
    }

    function draw() {
        const focused = document.activeElement instanceof HTMLElement && root.contains(document.activeElement)
            ? document.activeElement.dataset.focus : undefined
        const scroll = ['.ctl-boards', '.ctl-main'].map((s) => (root.querySelector(s) || { scrollTop: 0 }).scrollTop)
        root.replaceChildren(h('div.ctl-page', {}, [
            view.rail(state, actions), view.page(state, actions), state.showFile && view.fileView(state),
        ]))
        for (const [i, s] of ['.ctl-boards', '.ctl-main'].entries()) {
            const node = root.querySelector(s)
            if (node) {
                node.scrollTop = scroll[i]
            }
        }
        if (focused !== undefined) {
            // A reset takes its own button away, so go to the list beside it.
            const find = (name) => root.querySelector('[data-focus="' + CSS.escape(name) + '"]')
            const node = find(focused) || find(focused.replace(/^reset /, ''))
            if (node instanceof HTMLElement) {
                node.focus({ preventScroll: true })
            }
        }
    }

    /** @param {string} bundle */
    async function namesOf(bundle) {
        if (!bundle) {
            return {}
        }
        if (bundle === legacy.loadedBundle()) {
            return model.namesFromLive(legacy.liveMappings())
        }
        // Without the names the page still works.
        return api.pedalboardInfo(bundle).then(model.namesFromInfo, () => ({}))
    }

    /** Reads the settings shown, and how many each file holds. */
    async function refresh() {
        const mine = ++generation
        clearTimeout(retry)
        try {
            const [reply, names, counts] = await Promise.all([api.read(state.bundle), namesOf(state.bundle), api.counts()])
            if (mine === generation) {
                update({ reply, names, counts, error: '', loaded: legacy.loadedBundle() })
            }
        } catch (e) {
            if (mine === generation) {
                update({ reply: null, error: message(e) })
                if (isOpen) {
                    retry = setTimeout(refresh, RETRY_MS)
                }
            }
        }
    }

    /** @type {import('./view.js').Actions} */
    const actions = {
        pick(bundle) {
            update({ bundle, reply: null, added: [], error: '' })
            refresh()
        },

        async save(control, gesture, value) {
            if (!state.reply || saving) {
                draw() // puts the list back to what is saved
                return
            }
            const mine = ++generation
            saving = true
            try {
                const reply = await api.save(state.bundle, control, gesture, value, state.reply.revision)
                if (mine === generation) {
                    update({ reply, error: reply.stale ? 'These settings were changed elsewhere. Try again' : '' })
                }
            } catch (e) {
                if (mine === generation) {
                    update({ error: message(e) })
                }
                return
            } finally {
                saving = false
            }
            // The numbers can wait for the next refresh.
            api.counts().then((counts) => update({ counts }), () => { })
        },

        addChord(chord) {
            update({ added: state.added.concat(chord) })
        },

        toggleFile() {
            writeShowFile(!state.showFile)
            update({ showFile: !state.showFile })
        },
    }

    return {
        async open() {
            isOpen = true
            const loaded = legacy.loadedBundle()
            try {
                const boards = await api.boards()
                const shown = boards.some((b) => b.bundle === loaded) ? loaded : ''
                update({ boards, loaded, bundle: shown, reply: null, error: '' })
            } catch (e) {
                update({ error: message(e) })
            }
            await refresh()
        },

        close() {
            isOpen = false
            generation++
            clearTimeout(retry)
        },

        /** @param {string} where "device" or a bundle. */
        changed(where) {
            // Our own save comes back here too, and its reply is already on the way.
            if (isOpen && !saving && (where === 'device' || where === state.bundle)) {
                refresh()
            }
        },
    }
}
