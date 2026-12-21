// Sends a value per key (e.g. a scan's split line) to the server one at a
// time, newest wins: while one send for a key is in flight, only the
// newest value set after it is kept, and sent when it lands. Audit
// 2026-12-15 #18: Split Review's nudges were independent requests to an
// api with several worker processes, so they could land in any order and
// an older line overwrite a newer one.
//
// `settled(key)` resolves once everything set so far for the key has been
// sent -- true if it all landed, false if a send failed (onError has been
// told) -- so an action that reads the value on the server (approving a
// split cuts the pages at the saved line) can wait for it.
export class LatestValueSender<V> {
  private next = new Map<string, V>();
  private running = new Map<string, Promise<boolean>>();

  constructor(
    private send: (key: string, value: V) => Promise<unknown>,
    private onError: (key: string, err: unknown) => void
  ) {}

  set(key: string, value: V): void {
    this.next.set(key, value);
    if (!this.running.has(key)) {
      this.running.set(key, this.drain(key));
    }
  }

  busy(key: string): boolean {
    return this.running.has(key);
  }

  settled(key: string): Promise<boolean> {
    return this.running.get(key) ?? Promise.resolve(true);
  }

  private async drain(key: string): Promise<boolean> {
    try {
      while (this.next.has(key)) {
        const value = this.next.get(key) as V;
        this.next.delete(key);
        await this.send(key, value);
      }
      return true;
    } catch (err) {
      // Whatever was queued behind the failure is dropped too: the caller
      // reloads the server's own value rather than guess.
      this.next.delete(key);
      this.onError(key, err);
      return false;
    } finally {
      this.running.delete(key);
    }
  }
}
