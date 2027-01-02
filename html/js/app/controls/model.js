// SPDX-FileCopyrightText: 2026 pi-Stomp
// SPDX-License-Identifier: AGPL-3.0-or-later
// @ts-check

/**
 * What the Controls page knows, without the DOM and without the network.
 *
 * pi-Stomp decides which controls and actions exist. Do not list one here.
 * @module
 */

/**
 * @typedef {string | Record<string, string|number>} Action
 * @typedef {{ value: Action, label: string }} Choice
 * @typedef {{ channel: number, cc: number }} Link Channels count from 1.
 * @typedef {{ value: Action|null, label: string, source: 'standard'|'device'|'pedalboard', link: Link|null }} Setting
 * @typedef {{ id: string, label: string, choices: string, setting: Setting, inherited: Setting,
 *             is_set: boolean, usual: Action|null }} Gesture
 * @typedef {{ id: string, label: string, gestures: Gesture[] }} Control
 * @typedef {{ title: string, controls: Control[], addable: string[] }} Section
 * @typedef {{ sections: Section[], choices: Record<string, Choice[]> }} Model
 * @typedef {{ model: Model, revision: string, text?: string, gear?: string[], stale?: boolean }} Reply
 * @typedef {{ bundle: string, title: string }} Board
 * @typedef {{ key: string, label: string, value: Action|null }} Option
 */

/**
 * The same action gives the same key, whatever the order of its parts.
 * @param {Action|null} action
 * @returns {string}
 */
export function actionKey(action) {
    if (action === null || typeof action === 'string') {
        return JSON.stringify(action)
    }
    return JSON.stringify(Object.keys(action).sort().map((k) => [k, action[k]]))
}

/**
 * @param {Link} link
 * @returns {string}
 */
function linkKey(link) {
    return link.channel + ':' + link.cc
}

/**
 * Finds the parameters that a CC moves, from the mappings of the loaded pedalboard.
 * @param {Record<string, string>} mappings "/graph/instance/symbol" to a mapping URI.
 * @returns {Record<string, string[]>}
 */
export function namesFromLive(mappings) {
    /** @type {Record<string, string[]>} */
    const names = {}
    for (const port in mappings) {
        const match = /^\/midi-custom_Ch\.(\d+)_CC#(\d+)$/.exec(mappings[port] || '')
        if (match) {
            const at = port.lastIndexOf('/')
            add(names, { channel: Number(match[1]), cc: Number(match[2]) },
                port.slice(0, at).replace(/^\/graph\//, '').replace(/^\//, ''), port.slice(at + 1))
        }
    }
    return names
}

/**
 * The same, from a saved pedalboard. Its channels count from 0.
 * @param {any} info What /pedalboard/info/ gives.
 * @returns {Record<string, string[]>}
 */
export function namesFromInfo(info) {
    /** @type {Record<string, string[]>} */
    const names = {}
    for (const plugin of info.plugins || []) {
        const instance = plugin.instance.replace(/^\//, '')
        const ports = (plugin.ports || []).map((p) => [p.symbol, p.midiCC])
        for (const [symbol, map] of [[':bypass', plugin.bypassCC], ...ports]) {
            if (map && map.channel >= 0) {
                add(names, { channel: map.channel + 1, cc: map.control }, instance, symbol)
            }
        }
    }
    return names
}

/**
 * @param {Record<string, string[]>} names
 * @param {Link} link
 * @param {string} instance
 * @param {string} symbol
 */
function add(names, link, instance, symbol) {
    const key = linkKey(link)
    names[key] = (names[key] || []).concat(instance + ': ' + (symbol === ':bypass' ? 'Bypass' : symbol.replace(/^:/, '')))
}

/**
 * The parameters that a setting moves, or an empty list.
 * @param {Setting} setting
 * @param {Record<string, string[]>} names
 * @returns {string[]}
 */
export function linked(setting, names) {
    return (setting.link && names[linkKey(setting.link)]) || []
}

/**
 * What a setting does, in words.
 * @param {Setting} setting
 * @param {Gesture} gesture
 * @param {Record<string, string[]>} names
 * @returns {string}
 */
export function describe(setting, gesture, names) {
    const parameters = linked(setting, names)
    if (parameters.length) {
        return parameters.join(', ')
    }
    // A control that sends its own CC does nothing until a parameter learns it.
    const own = gesture.usual !== null && actionKey(setting.value) === actionKey(gesture.usual)
    return own ? 'Not assigned' : setting.label
}

/**
 * The list for one gesture. What the control does now is always in it.
 * @param {Gesture} gesture
 * @param {Model} model
 * @param {Record<string, string[]>} names
 * @returns {{ options: Option[], selected: string }}
 */
export function optionsFor(gesture, model, names) {
    /** @type {Option[]} */
    const options = []
    /** @param {Action|null} value @param {string} label */
    const put = (value, label) => {
        const key = actionKey(value)
        if (!options.some((o) => o.key === key)) {
            options.push({ key, label, value })
        }
    }
    const offered = model.choices[gesture.choices] || []
    const { setting, inherited, usual } = gesture
    if (usual !== null) {
        const same = [setting, inherited].find((s) => actionKey(s.value) === actionKey(usual))
        put(usual, same ? describe(same, gesture, names) : 'Not assigned')
    }
    for (const choice of offered) {
        put(choice.value, choice.label)
    }
    // Something written by hand, or only in an older file.
    for (const s of [inherited, setting]) {
        const snapshot = s.value !== null && typeof s.value === 'object' && 'snapshot' in s.value
        const known = offered.some((c) => actionKey(c.value) === actionKey(s.value))
        put(s.value, snapshot && !known ? s.label + ' (missing)' : describe(s, gesture, names))
    }
    return { options, selected: actionKey(setting.value) }
}

/**
 * The section with a row for each chord that the player added and did not set yet.
 * @param {Section} section
 * @param {string[]} added
 * @param {Model} model
 * @returns {Section}
 */
export function withAdded(section, added, model) {
    const ids = section.addable.filter((id) => added.includes(id))
    const nothing = (model.choices.hold || []).find((c) => c.value === 'none')
    /** @type {Setting} */
    const setting = { value: 'none', label: nothing ? nothing.label : '', source: 'standard', link: null }
    const rows = ids.map((id) => ({
        id,
        label: id,
        gestures: [{ id: 'hold', label: 'Hold', choices: 'hold', setting, inherited: setting, is_set: false, usual: null }],
    }))
    return {
        title: section.title,
        controls: section.controls.concat(rows),
        addable: section.addable.filter((id) => !ids.includes(id)),
    }
}

/**
 * The colour of a setting. See controls.css.
 * @param {Gesture} gesture
 * @param {Record<string, string[]>} names
 * @returns {'standard'|'device'|'pedalboard'}
 */
export function colour(gesture, names) {
    // A linked parameter belongs to the pedalboard, whoever chose the CC.
    return linked(gesture.setting, names).length ? 'pedalboard' : gesture.setting.source
}
