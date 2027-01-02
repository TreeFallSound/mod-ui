// SPDX-FileCopyrightText: 2026 pi-Stomp
// SPDX-License-Identifier: AGPL-3.0-or-later
// @ts-check

/**
 * Makes an element. A string child becomes a text node, so the text is always safe.
 * @param {string} tag Can hold classes after a dot: `div.ctl-row`.
 * @param {Record<string, any>} [props] A property that starts with "on" is an event listener.
 * @param {(Node|string|null|false)[]} [children]
 * @returns {HTMLElement}
 */
export function h(tag, props, children) {
    const [name, ...classes] = tag.split('.')
    const node = document.createElement(name)
    node.classList.add(...classes)
    for (const [key, value] of Object.entries(props || {})) {
        if (value === null || value === undefined || value === false) {
            continue
        }
        if (key.startsWith('on')) {
            node.addEventListener(key.slice(2), value)
        } else if (key in node) {
            node[key] = value
        } else {
            node.setAttribute(key, String(value))
        }
    }
    node.append(...(children || []).filter((c) => c !== null && c !== false))
    return node
}
