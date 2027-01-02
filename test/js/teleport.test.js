// SPDX-FileCopyrightText: 2012-2023 MOD Audio UG
// SPDX-License-Identifier: AGPL-3.0-or-later

/*
 * Teleported cables: the split/join map, and the one-post-per-load rule.
 *
 * Two layers here, because the bug they guard lived in the seam between them:
 *
 *  1. the pure map helpers (html/js/utils/teleport.js) -- serialise, deserialise, name
 *     uniqueness. No DOM involved.
 *  2. disconnect()'s decision to post or not (html/js/pedalboard.js). connect() aborts
 *     through disconnect() whenever an input is already taken, which during a load is
 *     every cable, so each of those used to POST the whole map: 121 POSTs on one board.
 *     The load path passes skipModified for exactly this reason, and disconnect ignored
 *     it. This test pins that a load posts nothing per cable, and that a user's split
 *     still posts.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { makeWindow } from './harness.js'

// Objects built inside the jsdom window have that window's Array/Object prototypes, so
// assert.deepEqual (which compares prototypes) rejects a structurally identical literal.
// Round-tripping through JSON puts them back in this realm.
const plain = (v) => JSON.parse(JSON.stringify(v))

function loadTeleportHelpers() {
    const ctx = makeWindow({ url: 'http://localhost:8888/' })
    ctx.load('js/utils/teleport.js')
    return ctx.window
}

// pedalboard.js needs jQuery UI's $.ui.intersect and the modgui JqueryClass dispatcher.
function loadPedalboard() {
    const ctx = makeWindow({ url: 'http://localhost:8888/' })
    ctx.$.ui = {}
    // The constructor builds a WaitMessage, and the file's drag helpers reach for
    // windowManager. Only the loading overlay and the window stack are stubbed: this test
    // is about which POSTs disconnect() makes, not about drawing.
    // Page globals index.html defines before any js/ file runs; pedalboard.js reads a few.
    ctx.window.eval('var T3K_API_KEY = ""; var PREFERENCES = {}; var USING_MOD_DEVICE = false; ' +
                    'var SITEURL = ""; var PEDALBOARD_VERSION = 2;')
    ctx.window.eval('function WaitMessage(){ this.start=function(){}; this.stop=function(){}; ' +
                    'this.stopIfNeeded=function(){}; this.startPlugin=function(){}; this.stopPlugin=function(){}; }')
    // jQuery UI shims the constructor calls while setting up the canvas. Real behaviour
    // here is drag/select machinery, which is not what this file is testing.
    ctx.window.eval('jQuery.fn.disableSelection = function(){ return this };' +
                    'jQuery.fn.enableSelection = function(){ return this };' +
                    'jQuery.fn.selectable = jQuery.fn.selectable || function(){ return this };')
    ctx.load('js/lib/jquery.svg.js')
    ctx.load('js/modgui.js')
    ctx.load('js/utils/teleport.js')
    ctx.load('js/pedalboard.js')

    const $ = ctx.$
    const el = $('<div id="pedalboard"><canvas id="canvas"></canvas></div>')
    $('body').append(el)

    // Every POST the page makes to the teleport endpoint, recorded rather than sent.
    const posts = []
    $.ajax = function (opts) {
        if ((opts.url || '').indexOf('/pedalboard/teleports') >= 0) {
            posts.push(opts.data)
        }
        if (opts.success) opts.success(true)
        return { done: () => {} }
    }

    const portDisconnects = []
    el.pedalboard({
        baseScale: 1,
        hardwareManager: { reset: () => {}, set: () => {} },
        windowManager: { create: () => {}, remove: () => {} },
        portConnect: (from, to, cb) => cb && cb(true),
        portDisconnect: (from, to, cb) => { portDisconnects.push([from, to]); cb && cb(true) },
        pluginLoad: () => {},
        pluginRemove: () => {},
        pluginMove: () => {},
        reset: () => {},
        getPluginsData: () => {},
    })
    return { ctx, el, posts, portDisconnects, $ }
}

// A jack as the pedalboard draws one: the output it came from, and its destination.
function makeJack($, parent, fromPort, toPort) {
    const output = $('<div mod-port="' + fromPort + '"></div>').appendTo(parent)
    const input = $('<div mod-port="' + toPort + '"></div>').appendTo(parent)
    const jack = $('<div mod-role="output-jack"></div>').appendTo(parent)
    jack.data('origin', output)
    jack.data('destination', input)
    jack.data('canvas', $('<div>'))
    jack.data('connected', true)
    return { jack, output, input }
}

test('an audio cable restored by the host does not mark the board edited', async () => {
    const { ctx, el, $ } = loadPedalboard()
    const w = ctx.window
    const ready = new Promise((resolve) => {
        w.WebSocket = class {
            constructor() { resolve() }
        }
    })
    w.desktop = { pedalboard: el }
    ctx.load('js/host.js')
    await ready
    w.pb_loading = false

    const source = '/graph/capture_3'
    const target = '/graph/plugin/in'
    const { jack, output } = makeJack($, el, source, target)
    jack.appendTo(output).data('connected', false)
    let edits = 0
    el.on('modified', () => { edits += 1 })

    w.ws.onmessage({ data: `connect ${source} ${target}` })

    assert.equal(el.data('connectionManager').connected(source, target), true)
    assert.equal(edits, 0)
    w.close()
})

test('teleportSerialise keeps only ports whose cable is live', () => {
    const w = loadTeleportHelpers()
    const map = w.teleportSerialise(
        { '/graph/a/out': 'Amp', '/graph/gone/out': 'Stale' },
        [{ from: '/graph/a/out', to: '/graph/b/in' }],
    )
    assert.deepEqual(plain(map), {
        names: { '/graph/a/out': 'Amp' },
        cables: ['/graph/a/out -> /graph/b/in'],
    })
})

test('teleportSerialise drops a name with no cable left', () => {
    const w = loadTeleportHelpers()
    const map = w.teleportSerialise({ '/graph/a/out': 'Amp' }, [])
    assert.deepEqual(plain(map), { names: {}, cables: [] })
})

test('teleport round-trips through serialise and deserialise', () => {
    const w = loadTeleportHelpers()
    const names = { '/graph/a/out': 'Amp' }
    const cables = [{ from: '/graph/a/out', to: '/graph/b/in' }]
    const back = plain(w.teleportDeserialise(plain(w.teleportSerialise(names, cables))))
    assert.deepEqual(back.names, names)
    assert.deepEqual(back.cables, cables)
})

test('teleportNameAvailable refuses a name another output holds', () => {
    const w = loadTeleportHelpers()
    const names = { '/graph/a/out': 'Amp' }
    assert.equal(w.teleportNameAvailable('Amp', '/graph/b/out', names), false)
    // the same output may keep its own name
    assert.equal(w.teleportNameAvailable('Amp', '/graph/a/out', names), true)
    assert.equal(w.teleportNameAvailable('Other', '/graph/b/out', names), true)
})

test('teleportDefaultName falls back to the port when the plugin has no name', () => {
    const w = loadTeleportHelpers()
    assert.equal(w.teleportDefaultName('', 'Input 1', {}), 'Input 1')
    assert.equal(w.teleportDefaultName('Amp', 'Out', {}), 'Amp Out')
})

test('disconnect during a load posts no teleport map', () => {
    const { el, posts, $ } = loadPedalboard()
    // The server's map arrives early in a load, so the generation IS set by the time the
    // cables are wired -- that is what made the per-cable post possible. Without this the
    // test would pass for the wrong reason (teleportsChanged posts nothing with no gen).
    el.pedalboard('applyTeleports', { names: {}, cables: [], gen: 7 })
    assert.equal(el.data('teleportGen'), 7, 'generation must be set for this test to mean anything')

    // The load path calls connect(..., skipModified=true); its abort branch reaches
    // disconnect with the same flag. One cable in, one cable's worth of nothing out.
    const { jack } = makeJack($, el, '/graph/a/out', '/graph/b/in')
    el.pedalboard('disconnect', jack, true)
    assert.deepEqual(posts, [], 'a load must not post a map per cable')
})

test('disconnect after a user action still posts the map', () => {
    const { el, posts, $ } = loadPedalboard()
    // A board has to be loaded before a user can disconnect anything: the generation is
    // the server's, and teleportsChanged deliberately posts nothing without it.
    el.pedalboard('applyTeleports', { names: {}, cables: [], gen: 7 })
    const { jack } = makeJack($, el, '/graph/a/out', '/graph/b/in')
    el.pedalboard('disconnect', jack)
    assert.equal(posts.length, 1, 'a user-driven disconnect must tell the server')
    assert.ok(posts[0].teleports.indexOf('cables') >= 0)
})
