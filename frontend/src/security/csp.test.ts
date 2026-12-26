import { contentSecurityPolicy, pageHeaders } from './csp'

const directive = (csp: string, name: string) =>
  csp
    .split('; ')
    .find((d) => d.startsWith(`${name} `))
    ?.slice(name.length + 1)

describe('contentSecurityPolicy', () => {
  it('allows only our own scripts, and calls only our own origin by default', () => {
    const csp = contentSecurityPolicy()
    expect(directive(csp, 'default-src')).toBe("'none'")
    expect(directive(csp, 'script-src')).toBe("'self'")
    expect(directive(csp, 'connect-src')).toBe("'self'")
    expect(csp).not.toMatch(/unsafe|\*|data:|blob:/)
  })

  it('adds exactly the configured origins, without paths, blanks or repeats', () => {
    const csp = contentSecurityPolicy({
      connectTo: ['https://ref.supabase.co/auth/', 'https://ref.supabase.co', '', undefined],
    })
    expect(directive(csp, 'connect-src')).toBe("'self' https://ref.supabase.co")
  })

  it.each(['http://api.example.com', 'nonsense', 'data:text/html,x'])(
    'refuses to build with an unsafe origin: %s',
    (url) => {
      expect(() => contentSecurityPolicy({ connectTo: [url] })).toThrow(/https origins|Invalid URL/)
    },
  )

  it('allows http for local development only', () => {
    expect(contentSecurityPolicy({ connectTo: ['http://localhost:8000'] })).toContain(
      'http://localhost:8000',
    )
  })

  it('adds the clickjacking rule, which only a real header can carry', () => {
    const headers = pageHeaders(contentSecurityPolicy())
    expect(headers['Content-Security-Policy']).toContain("frame-ancestors 'none'")
    expect(contentSecurityPolicy()).not.toContain('frame-ancestors')
  })
})
