// SPDX-FileCopyrightText: 2026 pi-Stomp
// SPDX-License-Identifier: AGPL-3.0-or-later

import { test } from 'node:test'
import assert from 'node:assert/strict'
import * as model from '../../html/js/app/controls/model.js'

const cc = (n, channel = 14) => ({ value: { cc: n }, label: 'CC ' + n, source: 'standard', link: { channel, cc: n } })
const word = (value, label, source = 'standard') => ({ value, label, source, link: null })
const press = (setting, inherited = setting, more = {}) => (
    { id: 'press', label: 'Press', choices: 'press', setting, inherited, is_set: false, usual: { cc: 60 }, ...more })
const MODEL = { sections: [], choices: { press: [{ value: 'none', label: 'Nothing' }], hold: [{ value: 'none', label: 'Nothing' }] } }

test('mappings of the loaded and of a saved pedalboard give the same names', () => {
    const live = model.namesFromLive({
        '/graph/comp/:bypass': '/midi-custom_Ch.14_CC#60',
        '/graph/amp/gain': '/midi-custom_Ch.14_CC#60',
        '/pedalboard/:bpm': '/midi-custom_Ch.1_CC#7',
        '/graph/amp/tone': '/hmi/knob1',
        '/graph/amp/bend': '/midi-custom_Ch.14_Pbend',
    })
    assert.deepEqual(live, { '14:60': ['comp: Bypass', 'amp: gain'], '1:7': ['pedalboard: bpm'] })

    const saved = model.namesFromInfo({ plugins: [
        { instance: 'comp', bypassCC: { channel: 13, control: 60 }, ports: [] },
        { instance: 'amp', bypassCC: { channel: -1, control: 0 }, ports: [{ symbol: 'gain', midiCC: { channel: 13, control: 60 } }] },
    ] })
    assert.deepEqual(saved, { '14:60': ['comp: Bypass', 'amp: gain'] })
})

test('a control that sends its own CC is named after what learned it', () => {
    const g = press(cc(60))
    assert.equal(model.describe(g.setting, g, {}), 'Not assigned')
    assert.equal(model.describe(g.setting, g, { '14:60': ['comp: Bypass'] }), 'comp: Bypass')
    assert.equal(model.describe(cc(99), g, {}), 'CC 99')
    assert.equal(model.colour(g, {}), 'standard')
    assert.equal(model.colour(g, { '14:60': ['comp: Bypass'] }), 'pedalboard')
})

test('the list holds what the control does now, once', () => {
    const plain = model.optionsFor(press(cc(60)), MODEL, {})
    assert.deepEqual(plain.options.map((o) => o.label), ['Not assigned', 'Nothing'])
    assert.equal(plain.selected, plain.options[0].key)

    const gear = word({ device: 'C4', cc: 1, channel: 2 }, 'C4: CC 1, channel 2', 'pedalboard')
    const byHand = model.optionsFor(press(gear, cc(60)), MODEL, {})
    assert.deepEqual(byHand.options.map((o) => o.label), ['Not assigned', 'Nothing', 'C4: CC 1, channel 2'])
    assert.equal(byHand.selected, model.actionKey({ cc: 1, channel: 2, device: 'C4' }))
})

test('a snapshot that is gone stays in the list, marked', () => {
    const gone = press(word({ snapshot: 'Lead' }, 'Snapshot: Lead', 'pedalboard'), cc(60))
    assert.ok(model.optionsFor(gone, MODEL, {}).options.some((o) => o.label === 'Snapshot: Lead (missing)'))
    const there = { ...MODEL, choices: { press: [{ value: { snapshot: 'Lead' }, label: 'Snapshot: Lead' }] } }
    assert.ok(!model.optionsFor(gone, there, {}).options.some((o) => o.label.includes('missing')))
})

test('an added chord gets a row, and leaves the list of those to add', () => {
    const section = { title: 'Extended', controls: [], addable: ['A+C', 'A+D'] }
    const shown = model.withAdded(section, ['A+D', 'gone'], MODEL)
    assert.deepEqual(shown.controls.map((c) => c.id), ['A+D'])
    assert.equal(shown.controls[0].gestures[0].setting.label, 'Nothing')
    assert.deepEqual(shown.addable, ['A+C'])
})
