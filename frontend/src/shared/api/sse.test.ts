import { SseParser } from './sse'

describe('SseParser', () => {
  it('parses complete messages with id, event and data', () => {
    const result = new SseParser().push('id: 7\nevent: model_run.delta\ndata: {"a":1}\n\n')
    expect(result.messages).toEqual([{ id: '7', event: 'model_run.delta', data: '{"a":1}' }])
  })

  it('handles chunks split anywhere, including mid-line', () => {
    const parser = new SseParser()
    const text = 'id: 1\nevent: x\ndata: hello\n\nid: 2\nevent: y\ndata: world\n\n'
    const messages = []
    for (const char of text) messages.push(...parser.push(char).messages)
    expect(messages.map((m) => [m.id, m.event, m.data])).toEqual([
      ['1', 'x', 'hello'],
      ['2', 'y', 'world'],
    ])
  })

  it('accepts CRLF and CR line endings, even split between chunks', () => {
    const parser = new SseParser()
    expect(parser.push('data: a\r').messages).toEqual([])
    expect(parser.push('\n\r\n').messages).toEqual([{ id: null, event: 'message', data: 'a' }])
    // A trailing lone CR might be half of a CRLF, so the parser waits for the next chunk.
    expect(parser.push('data: b\r\r').messages).toEqual([])
    expect(parser.push('data: c\n\n').messages).toEqual([
      { id: null, event: 'message', data: 'b' },
      { id: null, event: 'message', data: 'c' },
    ])
  })

  it('joins multi-line data and keeps the last id for later messages', () => {
    const parser = new SseParser()
    const result = parser.push('id: 3\ndata: one\ndata: two\n\ndata: three\n\n')
    expect(result.messages).toEqual([
      { id: '3', event: 'message', data: 'one\ntwo' },
      { id: '3', event: 'message', data: 'three' },
    ])
  })

  it('reports retry and heartbeat comments, and ignores frames without data', () => {
    const result = new SseParser().push('retry: 3000\n\n: keep-alive\n\nevent: lonely\n\n')
    expect(result.retryMs).toBe(3000)
    expect(result.comments).toBe(1)
    expect(result.messages).toEqual([])
  })

  it('ignores an invalid retry value and unknown fields', () => {
    const result = new SseParser().push('retry: soon\nfoo: bar\ndata: x\n\n')
    expect(result.retryMs).toBeNull()
    expect(result.messages).toHaveLength(1)
  })
})
