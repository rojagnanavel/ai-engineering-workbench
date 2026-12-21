/**
 * A Server-Sent Events parser for fetch() streams.
 *
 * Why not the browser's EventSource: it can't send an Authorization header,
 * and our API requires one. fetch() can, and gives us the same byte stream.
 *
 * Implements the parts of the SSE format (WHATWG HTML §9.2) the backend uses:
 * `id`, `event`, `data` (multi-line joined with "\n"), `retry`, `:` comments,
 * and LF / CRLF / CR line endings. Chunks can split anywhere, even mid-line
 * or mid-character, so the parser keeps whatever is incomplete for next time.
 */

export interface SseMessage {
  id: string | null
  event: string
  data: string
}

export interface SseParseResult {
  messages: SseMessage[]
  /** A new reconnection delay from a `retry:` line, if one arrived. */
  retryMs: number | null
  /** Comment lines seen (heartbeats); counted so callers can tell the stream is alive. */
  comments: number
}

export class SseParser {
  private buffer = ''
  private data: string[] = []
  private event = ''
  private id: string | null = null
  private sawData = false

  push(chunk: string): SseParseResult {
    const result: SseParseResult = { messages: [], retryMs: null, comments: 0 }
    this.buffer += chunk
    let match: RegExpExecArray | null
    const lineEnd = /\r\n|\r|\n/g
    let consumed = 0
    while ((match = lineEnd.exec(this.buffer)) !== null) {
      // A lone "\r" at the very end may be the first half of "\r\n": wait for more.
      if (match[0] === '\r' && match.index === this.buffer.length - 1) break
      this.line(this.buffer.slice(consumed, match.index), result)
      consumed = match.index + match[0].length
    }
    this.buffer = this.buffer.slice(consumed)
    return result
  }

  private line(line: string, result: SseParseResult): void {
    if (line === '') {
      if (this.sawData) {
        result.messages.push({
          id: this.id,
          event: this.event || 'message',
          data: this.data.join('\n'),
        })
      }
      this.data = []
      this.event = ''
      this.sawData = false
      return
    }
    if (line.startsWith(':')) {
      result.comments += 1
      return
    }
    const colon = line.indexOf(':')
    const field = colon === -1 ? line : line.slice(0, colon)
    let value = colon === -1 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    switch (field) {
      case 'data':
        this.data.push(value)
        this.sawData = true
        break
      case 'event':
        this.event = value
        break
      case 'id':
        if (!value.includes('\0')) this.id = value
        break
      case 'retry':
        if (/^\d+$/.test(value)) result.retryMs = Number(value)
        break
      default:
        break // unknown fields are ignored, per the spec
    }
  }
}
