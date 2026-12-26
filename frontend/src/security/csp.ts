/**
 * The Content Security Policy (ADR-016): the browser runs only our own script
 * files and talks only to our API and Supabase. Even if an attacker got markup
 * onto the page, it could neither run script nor send the session anywhere.
 *
 * Used by vite.config.ts, which puts it into the built index.html. Loosening
 * it needs a new ADR.
 */
export interface CspOptions {
  /** Other origins the app calls. Its own origin is always allowed. */
  connectTo?: (string | undefined)[]
}

/** Only the origin: a path or a stray `;` in a setting must not end up in the policy. */
function originOf(url: string): string {
  const parsed = new URL(url) // throws on nonsense, which fails the build
  const local = ['localhost', '127.0.0.1'].includes(parsed.hostname)
  if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && local)) {
    throw new Error(`The app may only call https origins, not "${url}"`)
  }
  return parsed.origin
}

export function contentSecurityPolicy({ connectTo = [] }: CspOptions = {}): string {
  const origins = connectTo.flatMap((url) => (url ? [originOf(url)] : []))
  const directives: Record<string, string[]> = {
    // Anything not listed below (frames, plugins, fonts, media…) is blocked.
    'default-src': ["'none'"],
    // No 'unsafe-inline' or 'unsafe-eval': injected <script> and onclick= don't run.
    'script-src': ["'self'"],
    'style-src': ["'self'"],
    'img-src': ["'self'"],
    'connect-src': ["'self'", ...new Set(origins)],
    'base-uri': ["'none'"], // no <base> to redirect our relative URLs
    'form-action': ["'self'"],
    // Turning a string into HTML or script throws, wherever it happens.
    'require-trusted-types-for': ["'script'"],
    'trusted-types': ["'none'"],
  }
  return Object.entries(directives)
    .map(([name, values]) => `${name} ${values.join(' ')}`)
    .join('; ')
}

/**
 * Response headers for whatever serves the built files. `vite preview` sends
 * them, so the e2e suite runs under them; production hosting must send the
 * same set. frame-ancestors (no clickjacking) works only as a real header.
 */
export function pageHeaders(csp: string): Record<string, string> {
  return {
    'Content-Security-Policy': `${csp}; frame-ancestors 'none'`,
    'X-Frame-Options': 'DENY',
    'X-Content-Type-Options': 'nosniff',
    // The Google redirect returns with ?code=…: never pass our URL on to others.
    'Referrer-Policy': 'no-referrer',
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
    'Cross-Origin-Opener-Policy': 'same-origin',
  }
}
