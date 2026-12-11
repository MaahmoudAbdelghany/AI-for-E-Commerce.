import { describe, expect, it } from "vitest";

import { consumeSseStream, createSseParser, type ParsedSseFrame } from "@/lib/sse";

describe("SSE incremental parser (T1.14)", () => {
  it("handles partial chunks, mixed CRLF/LF delimiters, comment heartbeats, and multi-event chunks", () => {
    const frames: ParsedSseFrame[] = [];
    const parser = createSseParser((frame) => frames.push(frame));

    parser.push(": heartbeat keep-alive\r\n\r\n");
    parser.push("event: intent\r\ndata: {\"action\":");
    expect(frames).toHaveLength(0);

    parser.push("\"search\",\"language\":\"ar\"}\r\n\r\n");
    expect(frames).toHaveLength(1);
    expect(frames[0]).toEqual({
      event: "intent",
      data: '{"action":"search","language":"ar"}',
    });

    // Multiple events arriving in a single chunk + multi-line data payload
    parser.push(
      'event: offers\ndata: {"top_offers":[]}\n\nevent: summary\ndata: {"reply":\ndata: "ok"}\n\n',
    );
    expect(frames).toHaveLength(3);
    expect(frames[1]).toEqual({ event: "offers", data: '{"top_offers":[]}' });
    expect(frames[2]).toEqual({ event: "summary", data: '{"reply":\n"ok"}' });
    parser.finish();
    expect(frames).toHaveLength(3);
  });

  it("consumeSseStream decodes split multi-byte UTF-8 Arabic sequences cleanly", async () => {
    const encoder = new TextEncoder();
    const fullBytes = encoder.encode(
      'event: summary\ndata: {"reply":"سماعة أنكر بلوتوث","status":"ok"}\n\nevent: done\ndata: {"status":"ok"}\n\n',
    );

    // Split inside multi-byte Arabic UTF-8 sequence deliberately
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(fullBytes.slice(0, 29));
        controller.enqueue(fullBytes.slice(29, 34));
        controller.enqueue(fullBytes.slice(34));
        controller.close();
      },
    });

    const frames: ParsedSseFrame[] = [];
    const count = await consumeSseStream(stream, (frame) => frames.push(frame));
    expect(count).toBe(2);
    expect(JSON.parse(frames[0]!.data)).toEqual({
      reply: "سماعة أنكر بلوتوث",
      status: "ok",
    });
    expect(frames[1]!.event).toBe("done");
  });
});
