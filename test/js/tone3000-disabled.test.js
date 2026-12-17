// SPDX-FileCopyrightText: 2026 MOD Audio UG
// SPDX-License-Identifier: AGPL-3.0-or-later

/*
 * The Tone3000 entry is offered only when the server says it is enabled AND a publishable
 * key is configured. The server folds both into one page global, T3K_ENABLED, and the
 * frontend must not build the entry when it is anything but 'true'.
 *
 * One flag drives both visible surfaces: parameter.t3k renders the {{#t3k}} button in
 * resources/settings.html, and the same branch pushes the "Browse tones" row into the
 * file list. Pinning the flag covers both; the row is asserted too because it is added
 * separately and could drift.
 */

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { makeWindow } from './harness.js'

const NAM_PORT = { fileTypes: ['nam', 'nammodel'], ranges: {}, files: [], basepaths: [] }

// loadFileTypesList(parameter, dummy, callback): dummy takes the synchronous path, so the
// file list is built from the ranges and the Tone3000 entry without any /files/list call.
function portWith(enabled) {
    const ctx = makeWindow({ url: 'http://localhost:8888/' })
    ctx.load('js/modgui.js')

    const port = JSON.parse(JSON.stringify(NAM_PORT))
    if (enabled !== undefined) {
        ctx.window.eval('var T3K_ENABLED = ' + JSON.stringify(enabled) + ';')
    }
    ctx.window.loadFileTypesList(port, true, function () {})
    return port
}

function browseRows(port) {
    return port.files.filter(f => f.fullname === 't3k://browse')
}

test('the entry is built when the page says it is enabled', () => {
    const port = portWith('true')
    assert.equal(port.t3k, true)
    assert.equal(browseRows(port).length, 1)
})

test('the switch turns the entry off even for a NAM port', () => {
    const port = portWith('false')
    assert.equal(port.t3k, false)
    assert.equal(browseRows(port).length, 0)
})

test('a page that never defines the global offers no entry', () => {
    // pedalboard.html, allguis.html and the SDK load modgui.js without the key, so there
    // is no way for them to reach Tone3000 by accident.
    const port = portWith(undefined)
    assert.equal(port.t3k, false)
    assert.equal(browseRows(port).length, 0)
})

test('the switch does not remove the entry from ports Tone3000 cannot serve', () => {
    // supportsT3K still decides which ports get an entry at all: AIDA-X models are not on
    // Tone3000, so enabling the feature must not add one for them.
    const ctx = makeWindow({ url: 'http://localhost:8888/' })
    ctx.load('js/modgui.js')
    ctx.window.eval("var T3K_ENABLED = 'true';")

    const port = JSON.parse(JSON.stringify({ fileTypes: ['aidax'], ranges: {}, files: [], basepaths: [] }))
    ctx.window.loadFileTypesList(port, true, function () {})

    assert.equal(port.t3k, false)
    assert.equal(browseRows(port).length, 0)
})
