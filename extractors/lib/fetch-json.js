// ochiFetchJson(url, site): fetch JSON with the page's cookies, or throw an error that says what went wrong.
// Sites answer an API call with an HTML page when the session is logged out, the request is blocked,
// or they are rate-limiting; JSON.parse on that gives only "Unexpected token '<'".
async function ochiFetchJson(url, site = location.hostname) {
  const res = await fetch(url, { credentials: 'include' });
  const type = res.headers.get('content-type') || '';
  const text = await res.text();
  const html = /html/i.test(type) || /^\s*</.test(text);
  if (res.ok && !html) {
    try {
      return JSON.parse(text);
    } catch (e) {
      throw new Error(`ochi: ${site} returned broken JSON (HTTP ${res.status}): ${e.message}`);
    }
  }
  const title = html ? (text.match(/<title[^>]*>([^<]*)<\/title>/i)?.[1] || '').replace(/\s+/g, ' ').trim() : '';
  const got = html ? `an HTML page${title ? ` ("${title.slice(0, 80)}")` : ''} instead of JSON` : 'an error';
  const moved = res.redirected ? `, redirected to ${res.url}` : '';
  let cause;
  if (res.status === 401 || res.status === 403) cause = 'not logged in in the ochi browser, or access is blocked';
  else if (res.status === 429) cause = 'rate-limited: wait a bit and retry';
  else if (res.status >= 500) cause = 'the site has a server error: retry later';
  else if (res.status === 404) cause = 'nothing at this address (deleted, private, or wrong URL)';
  else cause = 'probably a login or block page: the ochi browser may be logged out';
  throw new Error(`ochi: ${site} returned ${got} (HTTP ${res.status}${moved}) — ${cause}. ` +
                  `Open https://${site}/ with show() to check, log in there if needed, then retry.`);
}
