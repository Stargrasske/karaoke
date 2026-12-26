# Playlist analysis (facts and AI write-up)

What the analysis says about a saved playlist, and why it is split into two parts with two models. The code is `src/karaoke/playlist_analysis.py`; the MCP tool is `analyze_playlist(playlist_id, with_write_up)`. The playlists it reads are the generated Genre, Smart and Decade lists from [Smart playlists](../smart-playlists.md), but any saved playlist works.

## Two parts, two jobs

- **Facts** are computed from the database and never come from a model. They say how the playlist moves: whether it is sorted, how tempo and energy change across the night, how the years, genres and moods are spread, and how smoothly the keys follow each other.
- **Write-up** is optional and comes from Ollama. It has two pieces, from two models:
  - the **description and arc** come from `qwen3:4b-instruct` (the DJ model). It gets the facts and is told to use only them. It names the one or two artists with the most tracks and the most-viewed track, and says that a view count belongs to the video the track uses;
  - the **tagline** comes from `gemma3:1b`. It gets only the playlist title, with decades spelled out (`Decade: 1980s` becomes `Decade: eighties`), so it has no figures to repeat.

The write-up is labelled `ai_generated: true` and records which model wrote each part. Nothing is stored or published by the analysis itself. Review the text before it leaves the machine: a playlist description on YouTube Music is public once the list is UNLISTED or PUBLIC.

## How the facts are computed

Per track: release year (`track_year`, remasters excluded), BPM and energy and key (`track_analysis`), genre (the artist's top genre from `artist_genres`, which is what the Genre rules select by, with the track's own tag only as a fallback), and dominant mood (`track_moods`).

- **Sort.** The position is correlated (Spearman) with year, BPM and energy. A playlist is called sorted only when the correlation is at least 0.5 over at least 8 tracks. Every generated list so far comes out "no clear order": they are curated by feel, not sorted.
- **Arc.** The first third is compared with the last third. Tempo changes by 8 BPM or more are "rises" or "falls"; energy by 0.05 or more.
- **Decades and genres** are shares, not counts. `genre_neighbour_share` shows whether neighbouring tracks share a genre more often than chance.
- **Title check.** A "Genre: X" title is checked against the top tags. If X is missing from them, the write-up is told to say so.
- **Key smoothness** is the mean Camelot compatibility of neighbours. On the generated lists it sits around 0.4, which is close to random, so it says little here.
- `genres_known` is the number of tracks with a genre. Zero means the data is missing, not that there is no genre, and the write-up is told to say so.
- **Views** are YouTube view counts per track, from the scan described under [Hot on YouTube](#hot-on-youtube). A track without a count is left out of the view figures, and `popularity.known` says how many have one.

## Artists

Each track's artist is read from its credit. A credit such as "Queens Of The Stone Age / feat. Dave Grohl" counts as the band, Queens Of The Stone Age, and Dave Grohl is recorded as a guest. The top artists are the ones with the most tracks, and the guests are the names given after "feat.", "ft" or "featuring" in a credit or title.

- **Decade: 2010s:** 87 different artists across 99 tracks. The top five all have two tracks each (Vektor, Dinosaur Jr., Goat, The Claypool Lennon Delirium, Ty Segall), so no artist dominates. Five tracks feature a guest: Robert Smith, Wanz, Anna Naklab, Tricky and Lauren Bennett & GoonRock.
- **Genre: Stoner & Doom:** 75 different artists. The top two are Melvins and All Them Witches, three tracks each. Queens Of The Stone Age has two tracks, and one of them features Dave Grohl.

A guest is only counted when the credit or title says so. A guest written without "feat." is counted as part of the artist name, and a name cut short by a dash, bracket or slash is cut there too.[^1]

## Hot on YouTube

YouTube Music's playlist data has no view counts, and there is no YouTube Data API key in this setup. So `karaoke.youtube_views` reads each video's metadata with yt-dlp (no download, about three seconds a video) and stores the count in `yt_video_views`. It scans the videos in the generated Genre, Smart and Decade lists only, and skips any video it already has a count for.

- Run it with `python -m karaoke.youtube_views --workers 2`; `--dry-run` only counts the pending videos. Run it in the background, it takes about an hour for all the generated lists.
- About 1 to 2 in 100 lookups fail: the video is unavailable or private, or YouTube asks the client to sign in. A failed video is stored with its error and tried again on the next run.
- A count is for the video the playlist holds, which can be a cover, a live take or a remaster. It measures that recording, not the artist, so the write-up says so.

The popularity facts are the median count, the three most-viewed tracks and the three artists with the most views in total.

## Examples for review

Both examples come from the full view scan (3,645 of 3,690 videos have a count). The text is the model's output, unedited. It is AI-generated and is not reviewed for publication.

### Decade: 2010s

Tagline: Twenty-tens: Let's get nostalgic, baby!

> The playlist includes 99 tracks spanning the 2010s, primarily in genres like alternative rock and psychedelic rock, with a notable presence of angry and sad moods. The most-viewed track is 'Somebody That I Used to Know' by Gotye, with over 2.7 billion YouTube views. Artists like Vektor, Dinosaur Jr., and Ty Segall each appear twice, and the playlist features guest appearances by artists such as Robert Smith and Lauren Bennett & GoonRock.

Arc: energy falls

Checked against the facts: the 99 tracks, the 2010s, the most-viewed track and its 2.7 billion views (2,761,977,394), the two-track artists and the guests are right. "Primarily in genres like alternative rock" still overstates it: the top genre is 11%. The write-up does not say that Vektor, Dinosaur Jr., Ty Segall and two others are tied at two tracks each, so "Artists like" reads as more than it is.

### Genre: Stoner & Doom

Tagline: Let the shadows rise.

> The playlist includes 99 tracks spanning from 1992 to 2026, with a strong emphasis on stoner rock (65% share) and a notable presence of doom metal and psychedelic rock. Most tracks are from the 2000s and 2010s, with a median tempo of 123 BPM and a consistent, flat tempo arc. The mood is predominantly angry (71%), with minimal happy or tender tones. The most popular track, 'Let the Healing Begins' by T. J. White, has 20.5 million YouTube views, and the most-viewed artist is T. J. White. Dave Grohl appears as a featured guest on one track.

Arc: energy falls

Checked against the facts: the years (1992 to 2026), stoner rock at 65%, the 123 BPM median, the flat tempo arc, the 71% angry mood and the Dave Grohl guest are right. Two things are wrong or missing:
- The write-up does not name the artists with the most tracks (Melvins and All Them Witches, three each), which the prompt asks for.
- The facts list "How Soon Is Now" as an artist with 13.6 million views. That is a data error: one track in the playlist has its artist and title swapped (artist "How Soon Is Now", title "Johnny Marr Live At The Crazy Face Factory"). The write-up leaves it out, but it is in the artist and popularity facts. Fixing the row needs a decision from the owner, and is not done here.

## Earlier sample (before artists and views were added)

Facts, abridged: 99 tracks, years 2010 to 2019 (median 2013), median BPM 112 (p10 83, p90 152), tempo flat, energy falls, no clear order. Top genres: alternative rock 11%, psychedelic rock 8%, rock 8%. Moods: angry 40%, tender 24%, sad 22%, happy 13%.

Write-up as produced:

> Tagline: Twenty-tens: Let's party, let's go!
>
> Description: The playlist consists of 99 tracks spanning the 2010s, primarily in rock subgenres like alternative rock and psychedelic rock. The music has a median tempo of 112 BPM, with energy gradually falling throughout the night. Anger is the dominant mood, making up 40% of the tracks, followed by sadness and tenderness.
>
> Arc: energy falls

Checked against the facts: the years, the BPM, the falling energy and the 40% anger are right. "Primarily in rock subgenres" overstates it: the top genre is 11%. The tagline is pure wording and does not reflect the angry mood, which is the expected behaviour of a tagline that sees only the title.

## Measured behaviour

Six generated lists, both models, the same facts:

- **gemma3:1b with figures in its prompt invents them.** On Genre: Folk it said "spanning the 1980s and into the 2010s", where the facts give the 1980s 2% and the 2010s 46%. On Smart: Party it called the list "1980s rock and pop", where the facts give 30% to the 2000s.
- **qwen3:4b-instruct is faithful on numbers** in most cases, with small overstatements ("most songs are from the 1970s and 1990s" when the shares are 20% and 17%). A check that compares each percentage in the write-up with the facts is the next guard to add.
- **qwen3.5:4b** invented reasons ("the genre tags are missing") where the data was present. It was no better, so it is not used.
- **Early per-track genre tags were misleading.** Genre: Folk read as 33% punk because the Genre rules select by the artist's genre, not by the track's own tag. Switching the analysis to the artist's genre fixed it: Folk reads as folk at 35%.

## Running it

- CLI: `python -m karaoke.playlist_analysis <playlist_id>` (add `--no-llm` for facts only, `--model` and `--tagline-model` to override the two models).
- MCP: `analyze_playlist(playlist_id, with_write_up=True)`.
- Tests: `tests/test_playlist_analysis.py`. They cover sorting, the arc, decade shares, the title check, the Ollama-down path, the no-figures rule for taglines and the retry.

## Open questions

- Store the write-up (a field next to the saved playlist, or a dashboard view) or generate it on demand only.
- Run the percentage check on the description before it is shown.
- Push a reviewed description to YouTube Music (`edit_playlist` with a description) only after a human has read it.

[^1]: How the playlists are generated, which rules pick the tracks and how they are published is in the [smart playlists doc on GitHub](https://github.com/violetina/karaoke/blob/main/docs/smart-playlists.md). The figures on this page come from the saved playlists in the database. The description, arc and tagline are written by local models, are labelled as AI-generated, and are reviewed by a person before they are used anywhere public.
