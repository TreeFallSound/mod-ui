// SPDX-FileCopyrightText: 2026 pi-Stomp
// SPDX-License-Identifier: AGPL-3.0-or-later
// @ts-check

/**
 * The elements of the Controls page. Each function makes them from the state.
 * @module
 */

import * as model from './model.js'
import { h } from './dom.js'

/**
 * @typedef {object} State
 * @property {string} bundle The pedalboard shown. Empty for the device.
 * @property {import('./model.js').Board[]} boards
 * @property {Record<string, number>} counts
 * @property {import('./model.js').Reply|null} reply
 * @property {Record<string, string[]>} names
 * @property {string} loaded The loaded pedalboard.
 * @property {boolean} showFile
 * @property {string[]} added Chords with a row but no setting yet.
 * @property {string} error
 *
 * @typedef {object} Actions
 * @property {(bundle: string) => void} pick
 * @property {(control: string, gesture: string, value: import('./model.js').Action|null) => void} save
 * @property {() => void} toggleFile
 * @property {(chord: string) => void} addChord
 */

/** @param {number} n */
function badge(n) {
    const words = n + (n === 1 ? ' setting' : ' settings')
    return n ? h('span.ctl-count', { title: words, 'aria-label': words }, [String(n)]) : null
}

/**
 * @param {State} state
 * @param {Actions} actions
 */
export function rail(state, actions) {
    /** @param {string} bundle @param {string} cls @param {(Node|string|null|false)[]} children */
    const row = (bundle, cls, children) => h('button.' + cls, {
        type: 'button',
        'data-focus': 'rail ' + bundle,
        'aria-pressed': String(state.bundle === bundle),
        onclick: () => actions.pick(bundle),
    }, children)
    return h('nav.ctl-rail', { 'aria-label': 'What to change' }, [
        row('', 'ctl-device', [
            h('span.ctl-icon'), h('span.ctl-name', {}, ['Device']), badge(state.counts.device || 0),
        ]),
        h('div.ctl-boards', {}, state.boards.map((b) => row(b.bundle, 'ctl-board', [
            h('span.ctl-name', {}, [b.title]),
            b.bundle === state.loaded && h('span.ctl-loaded', {}, ['Loaded']),
            badge(state.counts[b.bundle] || 0),
        ]))),
    ])
}

/**
 * @param {import('./model.js').Control} control
 * @param {import('./model.js').Gesture} gesture
 * @param {State} state
 * @param {Actions} actions
 */
function cell(control, gesture, state, actions) {
    const reply = /** @type {import('./model.js').Reply} */ (state.reply)
    const { options, selected } = model.optionsFor(gesture, reply.model, state.names)
    const name = control.label + ' ' + gesture.label
    const colour = model.colour(gesture, state.names)
    const select = /** @type {HTMLSelectElement} */ (h('select', {
        'aria-label': name,
        'data-focus': control.id + ' ' + gesture.id,
        onchange: () => {
            const option = options.find((o) => o.key === select.value)
            actions.save(control.id, gesture.id, option ? option.value : null)
        },
    }, options.map((o) => h('option', { value: o.key, disabled: o.value === null }, [o.label]))))
    select.value = selected

    const inherited = model.describe(gesture.inherited, gesture, state.names)
    const fromDevice = state.bundle && !gesture.is_set && gesture.setting.source === 'device'
    return h('div.ctl-cell.ctl-from-' + colour + (gesture.is_set ? '.ctl-set' : ''), {}, [
        select,
        h('span.ctl-mark', {}, [
            gesture.is_set && h('button', {
                type: 'button',
                title: 'Reset to ' + inherited,
                'aria-label': 'Reset ' + name + ' to ' + inherited,
                'data-focus': 'reset ' + control.id + ' ' + gesture.id,
                onclick: () => actions.save(control.id, gesture.id, null),
            }, ['\u00d7']),
            fromDevice && h('span.ctl-icon', { role: 'img', title: 'Set on this Device', 'aria-label': 'Set on this Device' }),
        ]),
    ])
}

/**
 * @param {import('./model.js').Section} section
 * @param {State} state
 * @param {Actions} actions
 */
function renderSection(section, state, actions) {
    const chords = section.controls.every((c) => c.id.includes('+'))  // also when there are none yet
    const cells = (c) => c.gestures.map((g) => cell(c, g, state, actions))
    const rows = section.controls.map((c) => h('div.ctl-row', {}, [h('strong', {}, [c.label]), ...cells(c)]))
    if (!chords) {
        const heads = section.controls[0].gestures.map((g) => h('span', {}, [g.label]))
        return h('section', {}, [h('div.ctl-head', {}, [h('h3', {}, [section.title]), ...heads]), ...rows])
    }
    const adder = section.addable.length > 0 && h('select.ctl-add', {
        'aria-label': 'Add a chord',
        'data-focus': 'add',
        onchange: (e) => actions.addChord(e.target.value),
    }, [h('option', { value: '' }, ['Add a chord\u2026']), ...section.addable.map((n) => h('option', { value: n }, [n]))])
    return h('section', {}, [
        h('h3', {}, [section.title + ' (Hold)']), h('div.ctl-chords', {}, rows), adder,
    ])
}

/**
 * @param {State} state
 * @param {Actions} actions
 */
export function page(state, actions) {
    const board = state.boards.find((b) => b.bundle === state.bundle)
    const file = state.bundle ? 'pedalboard.yml' : 'device.yml'
    const reply = state.reply
    return h('main.ctl-main', {}, [
        h('div.ctl-title', {}, [
            h('h2', {}, [state.bundle ? (board ? board.title : '') : 'Device']),
            h('button.ctl-file', {
                type: 'button', 'aria-expanded': String(state.showFile), 'data-focus': 'file', onclick: actions.toggleFile,
            }, [file]),
        ]),
        h('p.ctl-error', { role: 'status' }, [state.error]),
        ...(reply ? reply.model.sections.map((s) => (
            renderSection(model.withAdded(s, state.added, reply.model), state, actions))) : []),
    ])
}

/** @param {State} state */
export function fileView(state) {
    const file = state.bundle ? 'pedalboard.yml' : 'device.yml'
    const text = (state.reply && state.reply.text) || ''
    return h('aside.ctl-text', { 'aria-label': file }, [h('h3', {}, [file]), h('pre', {}, [text])])
}
