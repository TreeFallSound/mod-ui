// SPDX-FileCopyrightText: 2026 pi-Stomp
// SPDX-License-Identifier: AGPL-3.0-or-later

/*
 * The seam between the legacy code and the Controls page.
 *
 * The window manager needs the registration at once, so the island loads in the
 * background. See docs/frontend-architecture.md, rule 4.2, and js/sfzbuilder.js.
 */
JqueryClass('controlsBox', {
    init: function (options) {
        var self = $(this)
        var root = self[0]

        var island = import('./app/controls/mount.js').then(function (module) {
            return module.mount(root)
        })
        island.catch(function (err) {
            console.error('Cannot load the Controls page', err)
            // Inline style, because the stylesheet can be the file that is absent.
            root.setAttribute('style', 'position:absolute;top:0;bottom:45px;left:0;right:0;z-index:2;'
                + 'background:#111;color:#fff;padding:40px')
            root.textContent = 'The Controls page did not load: ' + (err && err.message || err)
        })
        self.data('island', island)

        self.window($.extend({
            isMainWindow: true,
            windowName: "Controls",
            open: function () {
                island.then(function (it) { it.open() }, function () { })
            },
            close: function () {
                island.then(function (it) { it.close() }, function () { })
            },
        }, options))

        return self
    },

    changed: function (where) {
        $(this).data('island').then(function (it) { it.changed(where) }, function () { })
    },
})
