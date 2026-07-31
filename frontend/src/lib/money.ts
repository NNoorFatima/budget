/**
 * Money is integer paisa, mirroring `budget/money.py`. Floats are never used
 * for amounts anywhere in this project.
 *
 * `Paisa` is a *branded* type: at runtime it is an ordinary number, but the
 * phantom brand means a plain `number` cannot be passed where `Paisa` is
 * expected. That turns the one bug this codebase most fears - rupees handed to
 * something expecting paisa, silently off by 100x - into a compile error.
 * The only way to produce one is `paisa()` or `parseRupees()`, so every value
 * of this type has been through a deliberate conversion.
 */

declare const brand: unique symbol

export type Paisa = number & { readonly [brand]: 'Paisa' }

/** Assert that an integer already *is* paisa - e.g. straight off the API. */
export function paisa(minor: number): Paisa {
  if (!Number.isInteger(minor)) {
    throw new RangeError(`paisa must be a whole number, got ${minor}`)
  }
  return minor as Paisa
}

/** '1,200.50' -> 120050 paisa. Throws on anything unparseable. */
export function parseRupees(text: string): Paisa {
  const cleaned = text.trim().replace(/[,\s]/g, '')
  if (!cleaned || !/^-?\d*\.?\d*$/.test(cleaned) || cleaned === '.' || cleaned === '-') {
    throw new RangeError(`not a number: ${text}`)
  }
  // Scale as a string, not by multiplying - 12.05 * 100 is 1204.9999... in
  // binary floating point, and Math.round hiding that is how a rounding bug
  // gets in. Splitting on the point keeps it exact.
  const negative = cleaned.startsWith('-')
  const [whole, frac = ''] = cleaned.replace('-', '').split('.')
  const rounded = Number(frac[2] ?? 0) >= 5 ? 1 : 0
  const minor = Number(whole || 0) * 100 + Number(frac.slice(0, 2).padEnd(2, '0')) + rounded
  return paisa(negative ? -minor : minor)
}

/** 120050 -> 'Rs. 1,200.50'. Matches the `money` Jinja filter exactly. */
export function formatPaisa(minor: Paisa): string {
  const sign = minor < 0 ? '-' : ''
  const abs = Math.abs(minor)
  const whole = Math.floor(abs / 100).toLocaleString('en-US')
  const frac = String(abs % 100).padStart(2, '0')
  return `${sign}Rs. ${whole}.${frac}`
}

/**
 * Split into `parts` amounts that sum exactly to `total`. Leftover paisa go to
 * the first share, so a reconciliation against the transaction total always
 * balances. Mirrors `split_evenly` in money.py.
 */
export function splitEvenly(total: Paisa, parts: number): Paisa[] {
  if (parts < 1) throw new RangeError('parts must be >= 1')
  const base = Math.trunc(total / parts)
  const remainder = total - base * parts
  return Array.from({ length: parts }, (_, i) => paisa(base + (i < remainder ? 1 : 0)))
}
