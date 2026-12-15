/**
 * Evidence URLs come from web search results and fetched pages. Only http(s) links are
 * rendered as links, so a `javascript:` URL can never run in the app's page.
 */
export function safeHref(url: string | null | undefined): string | undefined {
  if (!url) return undefined;
  try {
    const u = new URL(url);
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : undefined;
  } catch {
    return undefined;
  }
}
