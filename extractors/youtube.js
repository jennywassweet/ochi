// ==Extractor==
// @name        youtube
// @match       https://www.youtube.com/watch?*
// @match       https://m.youtube.com/watch?*
// @wait        #movie_player
// @description YouTube video: title, channel, date, length, views, the description and the transcript (captions) with timestamps. Default language is the one spoken in the video; ochi_lang=<code> picks another caption track (e.g. ochi_lang=en), ochi_transcript=0 skips it.
// ==/Extractor==

async function extract() {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const here = new URL(location.href);
  const want = here.searchParams.get('ochi_lang');
  const withTranscript = here.searchParams.get('ochi_transcript') !== '0';
  const id = here.searchParams.get('v');
  const player = document.getElementById('movie_player');

  // a tab ochi just opened should stay quiet; a video the user is watching (look) is left alone
  const video = document.querySelector('video');
  if (video && (document.visibilityState === 'hidden' || video.currentTime < 1)) {
    video.muted = true;
    video.pause();
  }

  // the player's response follows in-site navigation; ytInitialPlayerResponse is the one the page loaded with
  let data = player?.getPlayerResponse?.();
  if (data?.videoDetails?.videoId !== id) data = window.ytInitialPlayerResponse;
  if (!data?.videoDetails || data.videoDetails.videoId !== id) {
    throw new Error('ochi: no video data on this page (YouTube may have changed it; take a snapshot)');
  }
  const d = data.videoDetails;
  const mf = data.microformat?.playerMicroformatRenderer || {};
  const time = s => {
    s = Math.floor(s);
    const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, sec = String(s % 60).padStart(2, '0');
    return h ? `${h}:${String(m).padStart(2, '0')}:${sec}` : `${m}:${sec}`;
  };

  const out = [
    `# ${d.title}`,
    [d.author, (mf.publishDate || mf.uploadDate || '').slice(0, 10), d.lengthSeconds && time(+d.lengthSeconds),
     d.viewCount && `${Number(d.viewCount).toLocaleString('en-US')} views`, d.isLiveContent && 'live'].filter(Boolean).join(' · '),
    `https://www.youtube.com/watch?v=${d.videoId}`,
  ];
  const status = data.playabilityStatus?.status;
  if (status && status !== 'OK') out.push(`[${status}: ${data.playabilityStatus.reason || 'not playable here'}]`);
  out.push('', '## Description', (d.shortDescription || '(none)').trim());
  if (!withTranscript) return out.join('\n');

  // caption tracks: kind "asr" is auto-generated, in the language spoken in the video
  const captions = data.captions?.playerCaptionsTracklistRenderer || {};
  const tracks = captions.captionTracks || [];
  const label = t => `${t.languageCode}${t.kind === 'asr' ? ', auto-generated' : ''}`;
  if (!tracks.length) return [...out, '', '## Transcript', '(this video has no captions)'].join('\n');
  const spoken = tracks.find(t => t.kind === 'asr')?.languageCode;
  const pick = (code) => code && (tracks.find(t => t.languageCode === code && t.kind !== 'asr') ||
                                  tracks.find(t => t.languageCode === code) ||
                                  tracks.find(t => t.languageCode.split('-')[0] === code.split('-')[0]));
  // without an auto-generated track, the one the player itself would show first
  const fallback = tracks[captions.audioTracks?.[captions.defaultAudioTrackIndex || 0]?.defaultCaptionTrackIndex];
  const track = pick(want) || pick(spoken) || fallback || tracks.find(t => t.kind !== 'asr') || tracks[0];
  const missing = want && !track.languageCode.startsWith(want.split('-')[0]) ? `; no ${want} track` : '';

  // 1. the player's own caption request (it carries the tokens YouTube wants), re-read as json3
  async function viaPlayer() {
    if (!player?.setOption) return null;
    const before = player.getOption?.('captions', 'track');
    try {
      player.loadModule?.('captions');
      await sleep(300);
      const list = player.getOption?.('captions', 'tracklist', { includeAsr: true }) || [];
      const opt = list.find(t => t.languageCode === track.languageCode && (t.kind || '') === (track.kind || ''))
        || { languageCode: track.languageCode, ...(track.kind ? { kind: track.kind } : {}) };
      player.setOption('captions', 'track', opt);
      const fits = name => {
        if (!name.includes('/api/timedtext')) return false;
        const q = new URL(name).searchParams;
        return q.get('lang') === track.languageCode && (q.get('kind') === 'asr') === (track.kind === 'asr') && q.has('pot');
      };
      let url;
      for (let i = 0; i < 35 && !url; i++) {
        url = performance.getEntriesByType('resource').map(e => e.name).filter(fits).at(-1);
        if (!url) await sleep(200);
      }
      if (!url) return null;
      const u = new URL(url);
      u.searchParams.set('fmt', 'json3');
      let text = '';
      for (let i = 0; i < 2 && !text; i++) {  // now and then the first answer is empty
        if (i) await sleep(700);
        const res = await fetch(u, { credentials: 'include' });
        text = res.ok ? await res.text() : '';
      }
      if (!text) return null;
      return (JSON.parse(text).events || [])
        .filter(e => e.segs)
        .map(e => ({ t: e.tStartMs / 1000, text: e.segs.map(s => s.utf8).join('') }));
    } catch (e) {
      return null;
    } finally {
      try {
        if (before?.languageCode) player.setOption('captions', 'track', before);
        else player.unloadModule?.('captions');
      } catch (e) { /* captions UI only */ }
    }
  }

  // 2. the "Show transcript" panel, read as a person would see it (its language is YouTube's choice)
  async function viaPanel() {
    const button = document.querySelector('ytd-video-description-transcript-section-renderer button');
    if (!button) return null;
    button.click();
    const sel = 'transcript-segment-view-model, ytd-transcript-segment-renderer';
    for (let i = 0; i < 50 && !document.querySelector(sel); i++) await sleep(200);
    await sleep(500);
    const seconds = s => (s || '').trim().split(':').reduce((a, n) => a * 60 + (+n || 0), 0);
    const rows = [...document.querySelectorAll(sel)].map(s => ({
      t: seconds(s.querySelector('.ytwTranscriptSegmentViewModelTimestamp, .segment-timestamp')?.textContent),
      text: s.querySelector('span[role=text], .segment-text')?.textContent || '',
    }));
    return rows.length ? rows : null;
  }

  let rows = await viaPlayer(), source = label(track) + missing;
  if (!rows) {
    rows = await viaPanel();
    source = 'from the transcript panel, language as YouTube shows it';
  }
  const others = tracks.filter(t => t !== track).map(label);
  out.push('', `## Transcript (${source})` + (others.length ? ` — other tracks: ${others.slice(0, 30).join('; ')}${others.length > 30 ? '; …' : ''}` : ''));
  if (!rows) return [...out, '(captions exist but could not be read; YouTube may have changed its player)'].join('\n');

  // one line per ~30 s keeps timestamps useful without a line per caption
  let line = null;
  for (const r of rows) {
    const text = r.text.replace(/\s+/g, ' ').trim();
    if (!text) continue;
    if (!line || r.t - line.t >= 30) {
      if (line) out.push(`[${time(line.t)}] ${line.parts.join(' ')}`);
      line = { t: r.t, parts: [] };
    }
    line.parts.push(text);
  }
  if (line) out.push(`[${time(line.t)}] ${line.parts.join(' ')}`);
  return out.join('\n');
}
