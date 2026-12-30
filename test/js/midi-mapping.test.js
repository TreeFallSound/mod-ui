// SPDX-FileCopyrightText: 2026 MOD Audio UG
// SPDX-License-Identifier: AGPL-3.0-or-later

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { makeWindow } from './harness.js'

const GAIN = '/graph/amp/gain'

function manager() {
    const ctx = makeWindow({ url: 'http://localhost:8888/' })
    ctx.window.eval('var HARDWARE_PROFILE = []; var Notification = function () {};')
    ctx.load('js/common.js')
    ctx.load('js/hardware.js')
    const enabled = []
    const hw = new ctx.window.HardwareManager({ setEnabled: (instance, symbol, on) => enabled.push(on) })
    return { hw, enabled }
}

const midi = hw => Array.from(hw.addressingsByActuator['/midi-learn'])

test('a parameter that loses its mapping is free again', () => {
    const { hw, enabled } = manager()
    hw.addMidiMapping('/graph/amp', 'gain', 0, 7, 0, 1)
    hw.addMidiMapping('/graph/amp', 'gain', 0, 7, 0.2, 0.8)
    assert.deepEqual(midi(hw), [GAIN])

    hw.removeMidiMapping('/graph/amp', 'gain')
    assert.deepEqual(midi(hw), [])
    assert.equal(hw.addressingsByPortSymbol[GAIN], undefined)
    assert.equal(hw.addressingsData[GAIN], undefined)
    assert.equal(enabled.pop(), true)
})

test('losing a MIDI mapping leaves a mapping of another type alone', () => {
    const { hw, enabled } = manager()
    hw.addressingsByPortSymbol[GAIN] = '/cv/graph/lfo/out'
    hw.removeMidiMapping('/graph/amp', 'gain')
    assert.equal(hw.addressingsByPortSymbol[GAIN], '/cv/graph/lfo/out')
    assert.deepEqual(enabled, [])
})
