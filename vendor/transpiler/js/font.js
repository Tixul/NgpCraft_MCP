// 8x8 system font, 256 codes — baked at build time by sync_font.py.
//
// The byte data lives in js/font_data.js as hex strings. We parse each entry
// once into a Uint8Array of 16 bytes matching the NGPC 2bpp packed tile layout
// (K2GETechRef §4-3-5-1). Tile data uses color index 3 for lit pixels and 0
// for background (transparent on scroll planes per K2GE) — same as the real
// BIOS, which ngpc_load_sysfont() calls with ra3 = 3 (low nibble = ink).
//
// On real hardware the BIOS SYSFONTSET loads SNK's font, which we can't
// redistribute. Ours is the clean-room font of the NgpCraft emulator's HLE
// BIOS, drawn by hand (same 256 codes: ASCII, katakana 0xA1..0xDF, hiragana,
// arrows, gauges; 0x1C..0x1F, SNK's logo, left blank). The contract is the
// BIOS one: all 256 tiles written, tile index == character code.

const NGPC_Font = (() => {
  const ASCII_MIN = 0x20;
  const ASCII_MAX = 0x7F;
  const KANA_MIN = 0xA1;   // half-width katakana, JIS X 0201 order
  const KANA_MAX = 0xDF;

  // Cache the parsed tiles so we only hex-decode once per page load.
  let cache = null;
  function get() {
    if (cache) return cache;
    cache = new Map();
    for (const [key, hex] of Object.entries(NGPC_FONT_DATA)) {
      const cp = Number(key);
      const bytes = new Uint8Array(16);
      for (let i = 0; i < 16; i++) {
        bytes[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
      }
      cache.set(cp, bytes);
    }
    return cache;
  }

  return { get, ASCII_MIN, ASCII_MAX, KANA_MIN, KANA_MAX };
})();

// Expose to globalThis so non-browser hosts (Node vm, Workers, electron) can
// access this binding — top-level `const` is otherwise script-scoped.
if (typeof globalThis !== 'undefined') globalThis.NGPC_Font = NGPC_Font;
