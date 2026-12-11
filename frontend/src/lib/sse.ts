export interface ParsedSseFrame {
  event: string;
  data: string;
}

export interface IncrementalSseParser {
  push: (chunk: string) => void;
  finish: () => void;
}

/**
 * Incremental Server-Sent Events parser handling partial chunks, CRLF/LF delimiters,
 * comment heartbeat lines (`:`), multi-line `data:` payloads, and multiple frames per chunk.
 */
export function createSseParser(onFrame: (frame: ParsedSseFrame) => void): IncrementalSseParser {
  let buffer = "";
  let eventName = "";
  let dataLines: string[] = [];

  const dispatchIfNonEmpty = () => {
    if (eventName.length === 0 && dataLines.length === 0) {
      return;
    }
    const frame: ParsedSseFrame = {
      event: eventName || "message",
      data: dataLines.join("\n"),
    };
    eventName = "";
    dataLines = [];
    onFrame(frame);
  };

  const processLine = (rawLine: string) => {
    const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
    if (line.length === 0) {
      dispatchIfNonEmpty();
      return;
    }
    if (line.startsWith(":")) {
      return;
    }
    const colonIdx = line.indexOf(":");
    const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
    const rawValue = colonIdx === -1 ? "" : line.slice(colonIdx + 1);
    const value = rawValue.startsWith(" ") ? rawValue.slice(1) : rawValue;

    if (field === "event") {
      eventName = value;
    } else if (field === "data") {
      dataLines.push(value);
    }
  };

  return {
    push(chunk: string) {
      buffer += chunk;
      let newlineIdx = buffer.indexOf("\n");
      while (newlineIdx !== -1) {
        const line = buffer.slice(0, newlineIdx);
        buffer = buffer.slice(newlineIdx + 1);
        processLine(line);
        newlineIdx = buffer.indexOf("\n");
      }
    },
    finish() {
      if (buffer.length > 0) {
        processLine(buffer);
        buffer = "";
      }
      dispatchIfNonEmpty();
    },
  };
}

/** Consume a Fetch `ReadableStream<Uint8Array>` as UTF-8 SSE frames and return event count. */
export async function consumeSseStream(
  body: ReadableStream<Uint8Array>,
  onFrame: (frame: ParsedSseFrame) => void,
  signal?: AbortSignal,
): Promise<number> {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8");
  let frameCount = 0;

  const parser = createSseParser((frame) => {
    frameCount += 1;
    onFrame(frame);
  });

  try {
    while (true) {
      if (signal?.aborted) {
        await reader.cancel(signal.reason).catch(() => {});
        throw signal.reason instanceof Error
          ? signal.reason
          : new DOMException("Aborted", "AbortError");
      }
      const { done, value } = await reader.read();
      if (done) {
        const tail = decoder.decode();
        if (tail.length > 0) {
          parser.push(tail);
        }
        parser.finish();
        break;
      }
      if (value && value.byteLength > 0) {
        parser.push(decoder.decode(value, { stream: true }));
      }
    }
  } finally {
    reader.releaseLock();
  }

  return frameCount;
}
