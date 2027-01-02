// SPDX-FileCopyrightText: 2026 pi-Stomp
// SPDX-License-Identifier: AGPL-3.0-or-later

import { test, beforeEach, afterEach } from 'node:test'
import assert from 'node:assert/strict'
import { JSDOM } from 'jsdom'

const RIG = '/boards/Rig.pedalboard'
const WORDS = { none: 'Nothing', tuner: 'Tuner', previous_snapshot: 'Snapshot -' }
const word = (value, source) => ({ value, label: WORDS[value], source, link: null })

/** One footswitch, whose hold can be set. */
class FakePiStomp {
    constructor() {
        this.saved = { [RIG]: null, '': null }
        this.revision = 1
        this.running = true
        this.saves = []
    }

    reply(bundle) {
        const value = this.saved[bundle]
        const inherited = word('previous_snapshot', 'standard')
        const gesture = {
            id: 'hold', label: 'Hold', choices: 'hold', inherited, is_set: value !== null, usual: null,
            setting: value === null ? inherited : word(value, bundle ? 'pedalboard' : 'device'),
        }
        return {
            revision: String(this.revision), text: '',
            model: {
                choices: { hold: Object.entries(WORDS).map(([v, label]) => ({ value: v, label })) },
                sections: [{ title: 'Footswitches', addable: [], controls: [{ id: 'A', label: 'A', gestures: [gesture] }] }],
            },
        }
    }

    async fetch(url, options) {
        const [path, query] = url.split('?')
        const give = (status, body) => ({ ok: status === 200, status, json: async () => body })
        if (path === '/pedalboard/list') {
            return give(200, [{ bundle: RIG, title: 'Rig' }, { bundle: '/factory/F', title: 'F', factory: true }])
        }
        if (!this.running) {
            return give(503, { error: 'pi-Stomp is not running' })
        }
        if (path === '/controls/summary') {
            return give(200, { counts: { device: 0, [RIG]: this.saved[RIG] === null ? 0 : 1 } })
        }
        if (path === '/controls/save') {
            const body = JSON.parse(options.body)
            this.saves.push(body)
            if (body.revision !== String(this.revision)) {
                return give(200, { ...this.reply(body.bundlepath || ''), stale: true })
            }
            this.saved[body.bundlepath || ''] = body.value
            this.revision++
            return give(200, this.reply(body.bundlepath || ''))
        }
        return give(200, this.reply(new URLSearchParams(query).get('bundlepath') || ''))
    }
}

let dom, pistomp, root, page
const q = (selector) => root.querySelector(selector)
const list = () => q('[data-focus="A hold"]')
const settle = async () => { for (let i = 0; i < 10; i++) await new Promise((r) => setImmediate(r)) }

function choose(value) {
    list().focus()
    list().value = JSON.stringify(value)
    list().dispatchEvent(new dom.window.Event('change'))
}

beforeEach(async (t) => {
    dom = new JSDOM('<div id="root"></div>', { url: 'http://pistomp.local/' })
    pistomp = new FakePiStomp()
    Object.assign(globalThis, {
        window: dom.window, document: dom.window.document, HTMLElement: dom.window.HTMLElement,
        CSS: { escape: (s) => s.replace(/"/g, '\\"') }, fetch: (...args) => pistomp.fetch(...args),
    })
    dom.window.desktop = { pedalboardBundle: RIG, hardwareManager: { addressingsByPortSymbol: {} } }
    root = document.getElementById('root')
    const { mount } = await import('../../html/js/app/controls/mount.js')
    page = mount(root)
    await page.open()
})

afterEach(() => page.close())

test('it opens on the loaded pedalboard, and lists only boards that can be edited', () => {
    assert.equal(q('h2').textContent, 'Rig')
    assert.deepEqual([...root.querySelectorAll('.ctl-board .ctl-name')].map((n) => n.textContent), ['Rig'])
    assert.equal(list().selectedOptions[0].textContent, 'Snapshot -')
})

test('a choice is saved, and reset takes it back, without losing the keyboard', async () => {
    choose('tuner')
    await settle()
    assert.equal(pistomp.saved[RIG], 'tuner')
    assert.ok(q('.ctl-set.ctl-from-pedalboard'))
    assert.equal(q('.ctl-board .ctl-count').textContent, '1')
    assert.equal(document.activeElement, list())

    const reset = q('[data-focus="reset A hold"]')
    reset.focus()
    reset.click()
    await settle()
    assert.equal(pistomp.saved[RIG], null)
    assert.equal(q('[data-focus="reset A hold"]'), null)
    assert.equal(document.activeElement, list())
})

test('a change made elsewhere is shown, not overwritten', async () => {
    pistomp.saved[RIG] = 'tuner'
    pistomp.revision++
    choose('none')
    await settle()
    assert.equal(pistomp.saved[RIG], 'tuner')
    assert.equal(list().selectedOptions[0].textContent, 'Tuner')
    assert.match(q('.ctl-error').textContent, /changed elsewhere/)
})

test('a change made elsewhere appears by itself', async () => {
    pistomp.saved[RIG] = 'tuner'
    page.changed('/boards/Other.pedalboard')
    await settle()
    assert.equal(list().selectedOptions[0].textContent, 'Snapshot -')
    page.changed(RIG)
    await settle()
    assert.equal(list().selectedOptions[0].textContent, 'Tuner')
})

test('with pi-Stomp stopped it says so, and recovers', async (t) => {
    t.mock.timers.enable({ apis: ['setTimeout'] })
    pistomp.running = false
    q('.ctl-device').click()
    await settle()
    assert.equal(q('.ctl-error').textContent, 'pi-Stomp is not running')
    assert.equal(list(), null)

    pistomp.running = true
    t.mock.timers.tick(3000)
    await settle()
    assert.equal(q('.ctl-error').textContent, '')
    assert.equal(q('h2').textContent, 'Device')
    assert.ok(list())
})
