import { derivedSecret, secretsMatch } from "./auth";
import { handleIngest, handleUpdate, type IngestBody } from "./bot";
import type { Env, TelegramUpdate } from "./types";

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);

    // Telegram delivers every message and button tap here. The secret header proves it's Telegram.
    if (request.method === "POST" && url.pathname === "/telegram") {
      const expected = await derivedSecret(env.TELEGRAM_BOT_TOKEN, "telegram-webhook");
      if (!secretsMatch(request.headers.get("X-Telegram-Bot-Api-Secret-Token"), expected)) {
        return new Response("Forbidden", { status: 403 });
      }
      const update = (await request.json()) as TelegramUpdate;
      // Answer Telegram right away and do the work in the background.
      ctx.waitUntil(handleUpdate(env, update).catch((err) => console.error("handleUpdate failed", err)));
      return new Response("OK");
    }

    // Results and test alerts from the GitHub ranker.
    if (request.method === "POST" && url.pathname === "/ingest") {
      const expected = await derivedSecret(env.TELEGRAM_BOT_TOKEN, "ranker-ingest");
      if (!secretsMatch(request.headers.get("X-Ranker-Auth"), expected)) {
        return new Response("Forbidden", { status: 403 });
      }
      const body = (await request.json()) as IngestBody;
      try {
        return json(await handleIngest(env, body));
      } catch (err) {
        console.error("ingest failed", err);
        return json({ sent: false, reason: String(err).slice(0, 200) }, 502);
      }
    }

    if (url.pathname === "/") return new Response("Wallet ranker bot is running. Analysis only, no trading.");
    return new Response("Not found", { status: 404 });
  },
} satisfies ExportedHandler<Env>;
