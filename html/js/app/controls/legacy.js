// SPDX-FileCopyrightText: 2026 pi-Stomp
// SPDX-License-Identifier: AGPL-3.0-or-later
// @ts-check

/**
 * The adapter to the legacy code.
 * This is the only file in the island that reads a global name.
 * @module
 */

/**
 * @returns {string} The bundle of the loaded pedalboard. Empty for one that was never saved.
 */
export function loadedBundle() {
    // @ts-ignore - a global from index.html.
    const desktop = window.desktop
    return (desktop && desktop.pedalboardBundle) || ''
}

/**
 * The MIDI mappings of the loaded pedalboard, including those not saved yet.
 * @returns {Record<string, string>} "/graph/instance/symbol" to a mapping URI.
 */
export function liveMappings() {
    // @ts-ignore - a global from index.html.
    const desktop = window.desktop
    return (desktop && desktop.hardwareManager && desktop.hardwareManager.addressingsByPortSymbol) || {}
}
