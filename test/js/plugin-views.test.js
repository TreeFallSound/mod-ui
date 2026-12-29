// SPDX-FileCopyrightText: 2026 MOD Audio UG
// SPDX-License-Identifier: AGPL-3.0-or-later

import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { makeWindow, stubAjax, HTML } from './harness.js'

const FACE = `<div>
    <div class="mod-plugin-name"><h1>{{label}}</h1></div>
    <select mod-role="presets"><option value=""></option><option value="urn:preset">Loud</option></select>
    {{#effect.parameters}}
    <div class="mod-enumerated" mod-role="input-parameter" mod-parameter-uri="{{uri}}" mod-widget="custom-select-path">
        <div class="mod-enumerated-list">
            {{#files}}<div mod-role="enumeration-option" mod-parameter-value="{{fullname}}">{{basename}}</div>{{/files}}
        </div>
    </div>
    {{/effect.parameters}}
</div>`
const SETTINGS = fs.readFileSync(path.join(HTML, 'resources/settings.html'), 'utf8')

const VIEWS = ['icon', 'settings', 'settingsPerformance', 'iconPerformance']

const file = name => ({ fullname: '/files/' + name, basename: name, basepath: '/files', dirname: '', filetype: 'ir' })

// A plugin with a file selector and a preset, every view of it made
function plugin(names) {
    const ctx = makeWindow({ url: 'http://localhost:8888/' })
    ctx.$.fn.resize = function () { return this }
    ctx.window.Element.prototype.scrollIntoView = function () {}
    ctx.load('js/modgui.js')

    const files = (names || ['a.wav', 'b.wav']).map(file)
    stubAjax(ctx, { '/files/list': () => ({ files }) })

    const effect = {
        uri: 'urn:x', name: 'x',
        presets: [{ uri: 'urn:preset', label: 'Loud' }, { uri: 'urn:other', label: 'Quiet' }],
        parameters: [{
            uri: 'urn:file', label: 'File', type: 'http://lv2plug.in/ns/ext/atom#Path', fileTypes: ['ir'],
            writable: true, path: true, files: files.slice(), basepaths: ['/files'],
            ranges: { minimum: '', maximum: '', default: '' }, units: {},
        }],
        gui: { iconTemplate: FACE, settingsTemplate: SETTINGS },
        ports: { control: { input: [], output: [] } },
    }
    const loaded = []
    const gui = new ctx.window.GUI(effect, {
        bypassed: false, loadDependencies: false, patchSet() {}, presetLoad: uri => loaded.push(uri),
    })
    gui.render('/graph/x', () => {})
    gui.performanceIcon()
    return { gui, files, loaded }
}

const selected = view => view.find('[mod-role=input-parameter] .selected').attr('mod-parameter-value')

test('a rename shows in every view', () => {
    const { gui } = plugin()
    gui.setLabel('Mine', false)

    assert.equal(gui.icon.find('.mod-plugin-name > h1').text(), 'Mine')
    assert.equal(gui.iconPerformance.find('.mod-plugin-name > h1').text(), 'Mine')
    assert.equal(gui.settings.find('.plugin-label').text(), ' - Mine')
    assert.equal(gui.settingsPerformance.find('.plugin-label').text(), ' - Mine')
})

test('every view follows the file after its list is refreshed', () => {
    const { gui, files } = plugin()
    files.push(file('new.wav'))
    gui.refreshPluginFileListParameter('/graph/x', gui.effect.parameters[0], '/files/new.wav')

    VIEWS.forEach(v => assert.equal(selected(gui[v]), '/files/new.wav', v))
    gui.setWritableParameterValue('urn:file', 'p', '/files/a.wav', null, true)
    VIEWS.forEach(v => assert.equal(selected(gui[v]), '/files/a.wav', v))
})

test('presets addressed to hardware are blocked in every view', () => {
    const { gui } = plugin()
    const blocked = () => VIEWS.map(v => v.startsWith('icon')
        ? gui[v].find('[mod-role=presets]').hasClass('disabled')
        : gui[v].find('.mod-presets').data('enabled') === false)

    gui.disable(':presets')
    assert.deepEqual(blocked(), [true, true, true, true])
    gui.enable(':presets')
    assert.deepEqual(blocked(), [false, false, false, false])
})

test('presets addressed before the performance face is made are blocked on it', () => {
    const { gui } = plugin()
    gui.iconPerformance = undefined
    gui.disable(':presets')

    assert.ok(gui.performanceIcon().find('[mod-role=presets]').hasClass('disabled'))
})

test('the preset menu on every face loads the preset', () => {
    const { gui, loaded } = plugin()
    gui.icon.find('[mod-role=presets]').val('urn:preset').change()
    assert.deepEqual(loaded, ['urn:preset'])
    gui.iconPerformance.find('[mod-role=presets]').val('urn:preset').change()
    assert.deepEqual(loaded, ['urn:preset', 'urn:preset'])
})

test('a long file list expands in both settings', () => {
    const { gui } = plugin(['a', 'b', 'c', 'd', 'e', 'f'])

    ;['settings', 'settingsPerformance'].forEach(v => {
        const list = gui[v].find('.mod-file-list')
        list.find('.file-list-btn-expand').click()
        assert.ok(list.hasClass('expanded'), v)
    })
})
