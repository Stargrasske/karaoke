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

## Livelier rewrites (gemma3:1b and hermes3:3b)

Each description above was given to a model with one instruction: rewrite it more lyrical and fun, keep every number and name, add nothing. Each model ran twice per list. The check here is automatic and only looks at numbers and names. A rewrite that passes can still get a fact wrong, so the notes are from reading each one. AI-generated; review before use.

| List | Model | Sample | Numbers | Names kept | Notes |
|---|---|---|---|---|---|
| Decade: 2010s | gemma3:1b | 1 | missing 99 | 7 of 7 | 99 is written as "ninety-nine", so the number check counts it as lost. Figures otherwise right; "a staggering 2.7 billion views" is kept. |
| Decade: 2010s | gemma3:1b | 2 | missing 2.7, 99 | 7 of 7 | The figure is changed: "2.7 billion" becomes "two. Seven billion". This is a wrong number, not a style choice. |
| Decade: 2010s | hermes3:3b | 1 | all kept | 7 of 7 | No changed figure or attribution found. The one of its two lines that carries the facts is accurate. |
| Decade: 2010s | hermes3:3b | 2 | missing 2010 | 7 of 7 | The year is dropped (no 2010s anywhere) and "alter-nation skies" is a made-up word. The figures are kept. |
| Genre: Stoner & Doom | gemma3:1b | 1 | all kept | 3 of 3 | Figures right. Adds an invented framing: "a whole decade of rock" for a list spanning 1992 to 2026. |
| Genre: Stoner & Doom | gemma3:1b | 2 | missing 1992, 2000, 2010, 2026, 65; new 26, 92 | 3 of 3 | Wrong attribution: "the artist, T. J. White, is a featured guest". T. J. White is the artist; Dave Grohl is the guest. |
| Genre: Stoner & Doom | hermes3:3b | 1 | missing 2010; new 20 | 3 of 3 | "20-teens" stands in for 2010s, which the number check flags. No wrong figure or attribution found. |
| Genre: Stoner & Doom | hermes3:3b | 2 | missing 2010; new 20 | 3 of 3 | Same "20-teens" stand-in. Otherwise the figures and the guest are right. |

#### Decade: 2010s

gemma3:1b, sample 1:

> Alright, gather ‘round, let’s crank up the vibes! This playlist is a swirling, dreamy journey through the 2010s, a sonic tapestry woven with angst and longing. We’ve got ninety-nine tracks, a deep dive into alternative rock and psychedelic vibes – think brooding melodies and moments of intense emotion. Seriously, this playlist is a *mood*.  And the reigning champion? ‘Somebody That I Used to Know’ by Gotye – a staggering 2.7 billion views!  Vektor, Dinosaur Jr., and Ty Segall all take center stage, appearing twice each, adding layers of sonic texture.  We’ve also got a delightful surprise with guest appearances from the legendary Robert Smith and the ethereal Lauren Bennett & GoonRock. Let’s get this party started!

gemma3:1b, sample 2:

> Alright, gather ‘round, let’s crank up the vibes! This playlist is a swirling storm of sound, a decade-long journey through the emotional landscape of the 2010s. We’ve got ninety-nine tracks, a sonic tapestry woven with the threads of alternative rock and that delightfully melancholic psychedelic vibe.  Seriously, you’ll be lost in the mood!  And the reigning champion? ‘Somebody That I Used to Know’ by Gotye – a staggering two. Seven billion views, folks!  It’s a vibe you’ll remember.  Vektor, Dinosaur Jr., and Ty Segall each take center stage, popping up twice, like vintage ghosts.  And let’s not forget the incredible guest appearances from Robert Smith and Lauren Bennett & GoonRock – a truly stellar lineup!

hermes3:3b, sample 1:

> Imagine yourself lost in the vibrant 2010s, where our sultry soundtrack whisks you through 99 enchanting tunes. The vibe? A heady blend of alternative and psychedelic wonders, painting tales of both fiery anger and melancholic hearts. 
> In this symphony of sounds, "Somebody That I Used to Know" by Gotye takes center stage, its mesmerizing melody having danced to over 2.7 billion delighted steps on YouTube. 
> Not only does it boast a stellar cast, but it also invites the likes of Vektor, Dinosaur Jr., and Ty Segall twice each, inviting you on a musical adventure with their special guest stars - Robert Smith and Lauren Bennett & GoonRock, to name a few.

hermes3:3b, sample 2:

> Imagine you're right in the heart of an electrifying decade journey, where 99 sizzling tracks whisk you through the alter-nation skies of alternative rock and psychedelic realms. Get ready to vibe with the melancholic beats that'll steal your heart - for 'Somebody That I Used to Know' by Gotye, a true view-counting sensation with over 2.7 billion captivating glances. Not one to miss: Vektor, Dinosaur Jr., and Ty Segall make their mark twice, while special guest appearances by Robert Smith and Lauren Bennett & GoonRock add a dash of magic to this vibrant playlist.

#### Genre: Stoner & Doom

gemma3:1b, sample 1:

> Alright, gather ‘round, music lovers! Let’s dive into a sonic journey, a swirling vortex of sound! We’ve got a whopping 99 tracks, a glorious tapestry woven from 1992 to 2026 – a whole decade of rock!  A whopping 65% of this playlist is fueled by the righteous fury of stoner rock, pulsing with the dark undertones of doom metal and the shimmering psychedelia of the 2000s and 2010s.  
> >
> > The tempo’s a steady, hypnotic 123 BPM, a comfortable groove that carries you along.  It’s a consistent, mellow vibe, leaning heavily into the anger – a palpable 71% of the feeling.  Think brooding, intense, and a little bit… restless.  
> >
> > And speaking of iconic moments, ‘Let the Healing Begins’ by T. J. White?  That track’s got a whopping 20.5 million views – a true testament to its power!  The most-viewed artist?  That’s T. J. White, of course!  And a fantastic cameo by Dave Grohl!  Prepare for a sonic experience that’s both heavy and strangely beautiful.

gemma3:1b, sample 2:

> Alright, gather ‘round, music lovers, let’s dive in! We’ve got a playlist that’s a wild ride, a sonic journey through the decades – 99 tracks, from ‘92 to ‘26, with a heavy dose of stoner rock and a healthy sprinkle of doom and psychedelia. Think hazy vibes and a steady, brooding beat – averaging a comfortable 123 BPM, a timeless groove.  The mood? Mostly furious – a deep, angry 71% – but with a touch of that unsettling, melancholic beauty that only the shadows can deliver. 
> >
> > And speaking of shadows, ‘Let the Healing Begins’ by T. J. White?  It’s a phenomenon, folks!  Over 20.5 million views, a true classic.  And the artist, T. J. White, is a featured guest – a real star!  We’ve got Dave Grohl gracing the stage, adding a little spark to the mix.  Get ready for a playlist that’s both intense and strangely comforting!

hermes3:3b, sample 1:

> Imagine yourself lost in the vibrant rhythm of our sultry karaoke stage, where 99 electrifying tunes await! From the year 1992 to 2026, these tracks are all set to rock your world, with a whopping 65% of them falling under the mesmerizing realm of stoner rock. Don't miss the spellbinding vibes of doom metal and psychedelic rock either!
> >
> > The majority of these groovy tunes hail from the 2000s and 20-teens, keeping the tempo soaring at a splendid 123 beats per minute. But hold on tight, because they all keep you on an exciting, flat tempo rollercoaster ride! The mood here is fiery and fierce, with an impressive 71% of the tunes expressing anger. But don't worry, there's hardly any room for happiness or tenderness in this electrifying playlist!
> >
> > And let's not forget the chart-topping hits! 'Let the Healing Begins' by the incredible T. J. White has managed to snag an impressive 20.5 million views on YouTube. Not to be outdone, T. J. White is the most-viewed artist in our playlist. And if that's not enough, Dave Grohl even graced one of these tunes with his magical touch as a featured guest!
> >
> > So, grab your headphones, crank up the volume, and get ready to lose yourself in the electrifying world of this playlist!

hermes3:3b, sample 2:

> Imagine yourself lost in the vibrant rhythm of our sultriest playlist, where 99 sizzling tracks await! From the cosmic year of 1992 to the groovy 2026, these tunes are all about that stoner rock magic, making it the heart-throb at 65% share. Don't miss the mesmerizing doom metal and psychedelic rock vibes that join the party.
> >
> > The majority of these timeless tunes hail from the electrifying 2000s and 20-teens, while keeping you grooving with a steady 123 beats per minute tempo. But get ready for a rollercoaster ride - this playlist's tempo stays flat and consistent, painting a picture of an ever-changing mood. 
> >
> > And oh boy, the mood here is fiery hot! A whopping 71% of these tunes are all about that angry vibe, leaving little room for happy or tender moments. But who needs those when we've got the colossal hit 'Let the Healing Begins' by T. J. White, racking up an impressive 20.5 million YouTube views! 
> >
> > As for the most-viewed artist, T. J. White takes the cake. But hey, even Dave Grohl made a special appearance on one of these tunes, adding a touch of rockstar magic to the mix.

Read this way: hermes3:3b kept the figures more reliably, but its "20-teens" stand-in and the dropped year are still errors. gemma3:1b is livelier, but it changed a figure and misattributed a guest in one sample each. Neither output should be published without a person reading it against the facts.

## Write-up benchmark: five models, two lists (text, reviewed)

The text the playlist write-up produces, from five models. Each model wrote the description and arc from the same facts, and the tagline from the title, twice per list. Lists: Decade: 1970s and Genre: Progressive Rock, on balanced, AC. Raw output: `writeup_bench.json` in the scratch folder. Every output was read against the facts. AI-generated; not for publication without review.

What the facts say, for checking: Decade: 1970s has 99 tracks, years 1970 to 1979, median tempo 123 BPM, energy falls, top genre progressive rock 12%, moods happy 37%, angry 34%. Top tracks: Bohemian Rhapsody (Queen) 2,129,048,516 views; Don't Stop 'Til You Get Enough 619,820,668; Rock With You 555,470,596. Top artists by views: Queen, Michael Jackson (1.18 billion), AC/DC. Track-count lead is a tie at two tracks. Genre: Progressive Rock has 99 tracks, years 1966 to 2026, median 2000, median tempo 123 BPM, energy falls, progressive rock 34%, alternative rock 19%, moods angry 46%, tender 26%. Top track: Carry On Wayward Son (Kansas) 196,697,380 views; top artists by views: Kansas, Bullet With Butterfly Wings, The Alan Parsons Project (82,042,466 across tracks). Track-count lead: Motorpsycho, Deep Purple, Ozric Tentacles, three each.

| model | outputs read | wrong claims | overstated | arc field | format |
|---|---|---|---|---|---|
| qwen3:4b-instruct | 4 | 1 | 5 | right in all 4 | right |
| llama3.2:3b | 4 | 2 | 0 | "builds" in all 4 (energy falls) | right |
| hermes3:3b | 4 | 4 | 0 | empty in all 4 | broken in all 4 (keys in the text) |
| ministral-3:3b | 4 | 5 | 1 | right | right; markdown bold in one |
| qwen2.5:3b | 4 | 3 | 2 | right | right |

Automatic number check: it caught the 213M and 4,789,651,616 figures. It also flagged 196, which is 196.7 million rounded down, so the check gives false alarms too. It did not catch wrong counts that happen to be real numbers in the facts ("99 years", "85 years"), and it cannot see a claim like "highest views" or "the majority". Those were found by reading.

Taglines: the production pipeline writes taglines with gemma3:1b, not these models. Here each model also wrote a tagline. Some came back empty after the digit and length filter (qwen3 and qwen2.5 on the 1970s list, both samples).

#### Decade: 1970s

**qwen3:4b-instruct, sample 1.** Tagline: none (rejected). Arc: energy falls.

> The playlist includes 99 tracks from the 1970s, primarily in rock and progressive rock genres, with a notable presence of Michael Jackson, Bee Gees, and Pink Floyd. The mood is mostly happy and angry, with a balanced mix of tender and sad tones. The most-viewed track is 'Bohemian Rhapsody' by Queen, with over 2 billion YouTube views, and Michael Jackson is both the most-played artist and has the highest views among artists. The energy of the playlist falls over time, and the tempo remains flat.

Review: Overstated: "primarily in rock and progressive rock" (progressive rock is 12%). Wrong: Michael Jackson "has the highest views among artists"; Queen has (2.1 billion vs 1.2 billion). "Most-played" overstates a tie at two tracks. Figures right.

**qwen3:4b-instruct, sample 2.** Tagline: none (rejected). Arc: energy falls.

> The playlist consists of 99 tracks spanning the 1970s, primarily in rock and progressive rock genres, with a median tempo of 123 BPM. It features a mix of moods, including happy and angry, with a notable presence of Michael Jackson, Bee Gees, and Pink Floyd. The most-viewed track is 'Bohemian Rhapsody' by Queen, with over 2 billion YouTube views, making it the most popular song in the collection.

Review: Overstated: "primarily in rock and progressive rock". Figures right (99 tracks, 123 BPM, 2 billion views).

**llama3.2:3b, sample 1.** Tagline: "Get funky with the groovy vibes of the seventies!". Arc: builds.

> This karaoke playlist features 99 tracks from the 1970s, with a focus on progressive rock, rock, and hard rock. The playlist includes popular tracks from artists like Michael Jackson and Queen, with a total of 4,789,651,616 views on YouTube. The playlist is curated to provide a fun and energetic experience.

Review: Wrong: "a total of 4,789,651,616 views". No such total exists in the facts. The arc field says "builds"; the energy falls.

**llama3.2:3b, sample 2.** Tagline: "Stayin Alive in the Groovy Seventies". Arc: builds.

> A curated karaoke playlist featuring 99 tracks from the 1970s, with a mix of progressive rock, rock, hard rock, post-punk, and blues rock genres. The playlist is designed to take the energy from happy to sad, with a focus on iconic tracks from artists like Michael Jackson and Queen.

Review: Vague but not wrong. The arc field says "builds"; the energy falls. "From happy to sad" is loose.

**hermes3:3b, sample 1.** Tagline: "Whimsic: Sing into the Seventies Night!". Arc: empty.

> "description: This curated karaoke playlist features a mix of hard rock, post-punk, and blues rock tracks from the 1970s. Artists like Michael Jackson, Bee Gees, and Pink Floyd have contributed to the happy, energetic mood of the night, with hits like 'Bohemian Rhapsody' and 'Don't Stop 'Til You Get Enough' as the most-viewed tracks on YouTube. 
> "arc: A journey through nostalgia and emotion."

Review: Format broken: the output is a quoted "description:" block, the arc is empty. The text itself is accurate.

**hermes3:3b, sample 2.** Tagline: "Whimsic: Sing into the Seventies Night!". Arc: empty.

> "description: This curated karaoke playlist features a diverse selection of hard rock, post-punk, and blues rock tracks from the 1970s. Artists like Michael Jackson, Bee Gees, and Pink Floyd are well-represented in the collection, with hits like 'Bohemian Rhapsody', 'Don't Stop 'Til You Get Enough', and 'Rock With You' drawing crowds to sing along to their timeless tunes.
> description: The night's energy gradually falls as the evening progresses, with a mix of happy, angry, tender, and sad moods reflected in the music. The tempo is relatively flat, and the songs have a median BPM of 123, with a range from 92 to 152 BPM.
> arc: A journey through the night's musical landscape, with a focus on the 1970s rock scene and its diverse subgenres."

Review: Format broken: the description is repeated under two keys and the arc is empty. Figures right; "range from 92 to 152" is the 10th-90th percentile.

**ministral-3:3b, sample 1.** Tagline: "*"Swing with sass, dance like the disco’s wildest dream!"*". Arc: slow-to-fading energy.

> A 99-track playlist of mostly 1970s songs, spanning progressive rock, rock, and hard rock. The most-viewed track is Queen’s *Bohemian Rhapsody* (213M YouTube views), while the top artists are Queen and Michael Jackson (both with over 1B views). The moods lean toward happy and angry, with a slow-to-moderate tempo that gradually loses energy.

Review: Wrong unit: "Bohemian Rhapsody (213M YouTube views)". It is 2.1 billion, ten times too small. The "over 1B" for Queen and Michael Jackson is right.

**ministral-3:3b, sample 2.** Tagline: "*"Sashay into the disco—glamour, beats, and pure joy!"*". Arc: upbeat with a gradual energy decline.

> This playlist features 99 tracks spanning the late 1970s, predominantly progressive rock or rock with a focus on energetic, happy, and angry themes. The most-viewed track is Queen’s *Bohemian Rhapsody* (YouTube), and the artists with the most tracks are Michael Jackson and the Bee Gees.

Review: Wrong: "the late 1970s" (the years run 1970 to 1979, median 1976). Overstated: "predominantly progressive rock or rock" (12%). Tie not mentioned: Michael Jackson and Bee Gees share the lead with three others.

**qwen2.5:3b, sample 1.** Tagline: none (rejected). Arc: The night starts with high-energy progressive rock and hard rock tracks, gradually shifting to a more mellow mood as the night progresses..

> The karaoke playlist features a diverse mix of progressive rock and hard rock tracks from the 1970s, with Michael Jackson and Pink Floyd dominating the list. The night's playlist is characterized by a gradual decline in energy, with the most popular tracks being Queen's 'Bohemian Rhapsody', Michael Jackson's 'Don't Stop 'Til You Get Enough', and 'Rock With You'.

Review: Overstated: "Michael Jackson and Pink Floyd dominating the list" (each has two tracks, tied with three others). Figures right otherwise.

**qwen2.5:3b, sample 2.** Tagline: none (rejected). Arc: The night starts with high-energy progressive rock tracks and gradually transitions to slower, tender songs, creating a balanced and engaging experience for the audience..

> The karaoke playlist is diverse, spanning 99 years with a strong emphasis on progressive rock and rock genres. The night's playlist features a mix of upbeat and slower tracks, with a focus on popular hits like 'Bohemian Rhapsody' and 'Don't Stop 'Til You Get Enough'. The energy arc is expected to fall, making the night a dynamic mix of high-energy and mellow songs.

Review: Wrong: "spanning 99 years" (99 tracks; the years run 1970 to 1979). Top artist not named.

#### Genre: Progressive Rock

**qwen3:4b-instruct, sample 1.** Tagline: "Soar with the stars on this rock journey through time and sound". Arc: energy falls.

> The playlist includes 99 tracks spanning from 1966 to 2026, with a strong focus on progressive rock (34% of tracks), followed by alternative rock and psychedelic rock. The mood is predominantly angry (46%), with notable shares of tender and happy moods. Tracks are mostly from the 1970s and 2000s decades, and the median tempo is 123 BPM. The most-viewed track is 'Carry on Wayward Son' by Kansas, with 196,697,380 YouTube views. The top artists by views are Kansas, Bullet With Butterfly Wings, and The Alan Parsons Project.

Review: Figures right (1966 to 2026, 34%, 46%, 123 BPM, 196,697,380). Overstated: "tracks mostly from the 1970s and 2000s" (25% each).

**qwen3:4b-instruct, sample 2.** Tagline: "Soar with the stars on this rock adventure". Arc: starts angry, fades into tender.

> The playlist includes 99 tracks spanning from 1966 to 2026, with a strong presence of progressive rock (34% of the genres), followed by alternative rock and psychedelic rock. The majority of the tracks are from the 1970s and 2000s, with a median tempo of 123 BPM and a consistent, flat tempo arc. The mood is predominantly angry (46%), with notable tender and happy elements. Tracks are curated without clear order, and the most-viewed track is 'Carry on Wayward Son' by Kansas, with over 197 million YouTube views. Artists like Motorpsycho, Deep Purple, and Ozric Tentacles each appear three times, and Kansas has the highest view count among artists.

Review: Figures right. Overstated: "the majority of the tracks are from the 1970s and 2000s" (50% together, not a majority). Kansas as the top artist by views is right.

**llama3.2:3b, sample 1.** Tagline: "Sonic Odyssey Awaits Your Vocal Mayhem Tonight". Arc: Build.

> This karaoke playlist features 99 tracks spanning from 1966 to 2026, with a focus on progressive rock and alternative rock. The playlist includes tracks with a range of moods, from angry to happy. The most popular track is 'Carry on Wayward Son' by Kansas, viewed over 196 million times on YouTube.

Review: Figures right where given, but thin: no artist, no share. The arc says "build"; the energy falls.

**llama3.2:3b, sample 2.** Tagline: "Let Loose and Get Progressive Tonight". Arc: builds.

> This karaoke playlist features 99 tracks spanning 85 years, with a focus on progressive rock and alternative rock. The playlist is curated to evoke a range of emotions, from anger to tender moments, and features a mix of iconic tracks and lesser-known gems. The energy of the playlist falls throughout the night.

Review: Wrong: "spanning 85 years" (1966 to 2026 is 60 years; 85 is the number of tracks with a known year). The arc says "builds"; the energy falls.

**hermes3:3b, sample 1.** Tagline: "Elevate to Melodic Heights of Progressive Rock". Arc: empty.

> "description: At tonight's karaoke night, you'll find a curated selection of progressive rock tracks from the 2000s and 2010s that lean towards tender and happy moods. The artists Deep Purple and Motorpsycho have the most tracks featured, with a mix of psychedelic and hard rock elements. The most-viewed track, 'Carry on Wayward Son' by Kansas, has over 196 million YouTube views. 
> "arc: From mellow to more energetic, building up to a climactic moment."

Review: Wrong: "progressive rock tracks from the 2000s and 2010s" (the list spans 1966 to 2026). Wrong mood: "lean towards tender and happy" (angry is 46%). Format broken; the arc is empty.

**hermes3:3b, sample 2.** Tagline: "Elevate to Elysian Melodies". Arc: empty.

> "description: At tonight's karaoke night, attendees will find a curated selection of progressive rock tracks from the 2000s and 2010s, featuring artists like Motorpsycho, Deep Purple, and Ozric Tentacles. The most-viewed track, 'Carry on Wayward Son' by Kansas, has garnered over 196 million YouTube views. The night's mood leans towards the tender and happy, with a few angry and sad tracks mixed in. 
> "arc: Building to a crescendo of euphoria and exploration, the night will gradually transition into a reflective journey, ending with a serene, tender finale."

Review: Wrong: the same decade claim, and "the night's mood leans towards tender and happy, with a few angry and sad tracks" (angry is the top mood, not a few tracks). Format broken; the arc is empty.

**ministral-3:3b, sample 1.** Tagline: "*"Melodies that dance between chaos and grace!"*". Arc: energetic then reflective.

> This playlist features **99 tracks** spanning from **1966 to 2026**, with a median release year of **2000**. The majority of songs are **progressive rock** (34%) with strong moods of **angry** (46%) and **tender** (26%). Most popular on YouTube is *Carry on Wayward Son* by **Kansas**, with over **196 million views** on its video.

Review: Wrong: "the majority of songs are progressive rock (34%)". Figures otherwise right.

**ministral-3:3b, sample 2.** Tagline: "*"Sing along to the wild, wobbling symphony!"*". Arc: rock-heavy, emotional energy drop.

> This playlist features 99 tracks spanning from 1966 to 2026, predominantly from the 2000s. The majority of songs belong to **progressive rock** (34%) and are intended to evoke an **angry** or **tender** mood. The night’s vibe is steady in tempo but descends in energy.

Review: Wrong: "predominantly from the 2000s" (25%, same as the 1970s) and "the majority ... progressive rock (34%)".

**qwen2.5:3b, sample 1.** Tagline: "Rock Beyond the Stars". Arc: progresses then declines.

> The karaoke playlist for the night is heavily influenced by progressive rock, featuring a mix of older and more recent tracks. The playlist is diverse, with a strong presence of progressive rock songs, but also includes a few alternative rock and punk rock tracks. The night's energy arc is characterized by a steady progression, with a slight decline towards the end, reflecting the mood arc. The most popular track, with over 196 million views, is 'Carry On Wayward Son' by Kansas, which is also one of the most performed tracks in the playlist.

Review: Unsupported: "one of the most performed tracks". Overstated: "a few alternative rock and punk rock tracks" (alternative rock is 19%).

**qwen2.5:3b, sample 2.** Tagline: "Rock Your Socks Off Progressive". Arc: The night begins with a mix of classic and modern progressive rock tracks, gradually shifting to a more subdued mood as the night progresses..

> The karaoke playlist for the night is a diverse selection of progressive rock tracks, with a strong emphasis on angry moods and a median BPM of 123. The playlist, spanning from 1966 to 2026, features a mix of classic and modern progressive rock artists like Motorpsycho, Deep Purple, and Ozric Tentacles. The most popular tracks include 'Carry On Wayward Son' by Kansas and 'Eye In The Sky (1982)' by The Alan Parsons Project, with the latter having the highest YouTube views at 82,042,466. The night's energy arc is characterized by a slow decline.

Review: Wrong: "the latter [Eye In The Sky] having the highest YouTube views at 82,042,466". Kansas, "Carry On Wayward Son", has the highest (196.7 million). 82,042,466 is the Alan Parsons total across tracks.

## Write-up benchmark v2: claims variant (text reviewed)

The same two lists and five models, two samples each, description only. The v2 variant does not hand the model the facts. Code computes each claim as one plain line: counts, decade and genre shares, a "majority" or "largest" word only when the rule allows it, ties named as ties, and the figures exactly as they appear in the data. The model writes two or three sentences from those lines, with a JSON schema enforced by Ollama. Raw output: `writeup_bench_v2.json` in the scratch folder. Every output was read against the claim lines. AI-generated; not for publication without review.

Scores, v1 (facts prompt) against v2 (claims prompt), 20 outputs each:

| | v1 facts | v2 claims |
|---|---|---|
| outputs with a number not in the claim lines | 10 of 20 | 2 of 20 (both are correct restatements, see the notes) |
| outputs with an empty arc field | 4 of 20 | 0 of 20 |
| arc field (energy and tempo) matches the data | not scored in v1 review | 10 of 20 right, 10 wrong or vague |

Timing, median seconds per description: 

| model | v2 claims median (range) | v1 facts median, earlier run |
|---|---|---|
| qwen3:4b-instruct | 22.6 s (20.5 to 30.1) | 50.9 s |
| llama3.2:3b | 8.1 s (4.2 to 14.0) | 25.2 s |
| hermes3:3b | 8.8 s (8.5 to 20.6) | 35.1 s |
| ministral-3:3b | 14.9 s (10.1 to 17.2) | 30.7 s |
| qwen2.5:3b | 10.9 s (7.9 to 17.5) | 31.2 s |

The v2 run used the power-saver profile; the v1 run used balanced, so the two columns are not directly comparable. The v2 times are on power-saver for the same models in the same session, so compare them with each other.

What the review found, by model (four outputs each):

- qwen3:4b-instruct: no wrong claim, no invented content, arc right in all four. The cleanest result on both lists.
- llama3.2:3b: arc wrong in three of four. "Ordered randomly" in two. One wrong claim ("top three tracks shared by three artists"). Its "60 years" is correct arithmetic.
- hermes3:3b: a wrong claim in all four outputs. It joins the decade to the genre, or calls progressive rock the majority.
- ministral-3:3b: no wrong figure. Four outputs with wording problems: "averaging", "deliberately", "dominating", and flourish arcs. Markdown bold in three.
- qwen2.5:3b: energy wrong in three of four (it says steady or building when energy falls). Invented content in both Progressive Rock outputs.

The arc field is the weak point across the models. It is still model-written, and it is the field the models most often get wrong. The next change is to compute the arc in code from the tempo and energy claims, so the model only writes the description.

#### Decade: 1970s

**qwen3:4b-instruct, sample 1.** Arc: energy falls across the night. Time: 21.6 s.

> The playlist has 99 tracks, all from the 1970s, with a median year of 1976. Tracks span a median tempo of 123 BPM, from 92 to 152 BPM in the 10th to 90th percentile, and tempo stays flat across the night. The top tags are progressive rock at 12%, rock at 11%, and hard rock at 8%, with no single genre reaching half the tracks. Queen has the most viewed track with 2,129,048,516 views, and their summed video views are highest at that number.

Review: Clean. Every figure and claim matches; arc right.

**qwen3:4b-instruct, sample 2.** Arc: energy falls across the night. Time: 20.5 s.

> The playlist has 99 tracks, all from the 1970s, with a median tempo of 123 BPM and a range from 92 to 152 BPM. No single genre reaches half the tracks, with progressive rock at 12%, rock at 11%, and hard rock at 8%. The most-viewed track is Bohemian Rhapsody by Queen, with 2,129,048,516 views, and Queen's summed video views are highest at that number. The order does not follow year, tempo, or energy, and mood ranges from happy 37% to angry 34%.

Review: Clean. Arc right.

**llama3.2:3b, sample 1.** Arc: Unpredictable. Time: 14.0 s.

> The playlist has 99 tracks, with 100% from the 1970s, and a median tempo of 123 BPM. The energy falls across the night, with a mood of happy 37% and angry 34%. The top tracks are shared by multiple artists, with the most-viewed track being Bohemian Rhapsody by Queen.

Review: Arc "Unpredictable" contradicts the energy claim (energy falls). "Shared by multiple artists" is vague for a five-way tie.

**llama3.2:3b, sample 2.** Arc: Ebb and Flow. Time: 8.5 s.

> The playlist features 99 tracks from the 1970s, with a median tempo of 123 BPM and a tempo range of 92 to 152 BPM. The energy levels decrease across the night, but the tracks are ordered randomly. The top artists include Michael Jackson, Bee Gees, Frank Zappa, and Pink Floyd, with the most popular track being Bohemian Rhapsody by Queen.

Review: "Ordered randomly" goes beyond the claim (the order does not follow year, tempo or energy). Arc "Ebb and Flow" contradicts the fall.

**hermes3:3b, sample 1.** Arc: A steady karaoke night with a consistent tempo and energy.. Time: 20.6 s.

> The playlist contains 99 tracks all from the 1970s decade. Most tracks are progressive rock, rock, and hard rock with a majority (100%) being from the 1970s. The median tempo is 123 BPM with a range of 92 to 152 BPM, and the energy levels stay flat throughout the night. Enjoy a happy and slightly angry mood with 37% happy tracks and 34% angry tracks. The playlist features 85 different artists, with a top count of 2 tracks each for Michael Jackson, Bee Gees, Frank Zappa, Pink Floyd, and Kiss. The most-viewed track is 'Bohemian Rhapsody' by Queen, with 2,129,048,516 views of its YouTube video.

Review: Wrong: "Most tracks are progressive rock, rock and hard rock" (12%, 11%, 8%; no majority). Arc "energy levels stay flat" is wrong.

**hermes3:3b, sample 2.** Arc: A steady journey through the decades of 1970s music, with a gradual energy decline.. Time: 8.8 s.

> The playlist contains 99 tracks all from the 1970s decade. Most tracks are progressive rock, rock, or hard rock with a top tag distribution of 12% progressive rock, 11% rock, and 8% hard rock. The mood is predominantly happy with 37% of tracks and slightly angry with 34% of the tracks.

Review: Wrong: "Most tracks are progressive rock, rock, or hard rock". "Predominantly happy" overstates 37%.

**ministral-3:3b, sample 1.** Arc: Flat beats, then a slow decline in fire. Time: 17.2 s.

> This playlist features **99 tracks** spanning the **1970s**, with tracks chosen from **1970 to 1979**, averaging the median year **1976**. The songs vary in tempo from **92 to 152 BPM**, keeping a **flat tempo** throughout the night while the **energy drops** as the evening progresses, though the order does not prioritize year, tempo, or energy.

Review: No wrong figure. "Averaging the median year" misuses the word. Arc "a slow decline in fire" is a flourish. Markdown bold.

**ministral-3:3b, sample 2.** Arc: Upbeat to downtempo. Time: 10.1 s.

> The playlist boasts 99 tracks spanning 1970–1979, with a median year of 1976 and a tempo averaging 123 BPM (ranging from 92 to 152). Though all tracks are from the 1970s, moods are mixed—happy at 37% and angry at 34%—and energy deliberately declines over the night.

Review: No wrong figure. "Energy deliberately declines" invents an intent. Arc right.

**qwen2.5:3b, sample 1.** Arc: The night starts with a mix of diverse songs and gradually builds up energy as the evening progresses.. Time: 11.3 s.

> This night’s karaoke playlist features a majority of tracks from the 1970s, with a consistent 123 BPM throughout, ensuring a steady energy level. The playlist avoids a genre-centric approach, mixing a diverse array of artists and songs that span various moods and tempos.

Review: Wrong: "maintaining a steady energy level" (energy falls). Arc "builds up energy" is wrong.

**qwen2.5:3b, sample 2.** Arc: As the night progresses, the energy will remain steady, allowing for a diverse selection of songs that cater to various moods and genres.. Time: 7.9 s.

> Our karaoke playlist features tracks from the 1970s, with a median tempo of 123 BPM and a flat order across the night. With no single genre dominating, we aim to keep the energy and mood lively for our guests, with a focus on progressive rock, rock, and hard rock.

Review: Wrong: "energy will remain steady" (energy falls). "A flat order" misreads the order claim.

#### Genre: Progressive Rock

**qwen3:4b-instruct, sample 1.** Arc: energy falls. Time: 30.1 s.

> The playlist has 99 tracks, spanning from 1966 to 2026 with a median year of 2000. The 1970s have the largest share of tracks at 25%, and no single genre reaches half the tracks, with progressive rock at 34%, alternative rock at 19%, and psychedelic rock at 6%. Median tempo is 123 BPM, with 96 to 162 BPM covering the 10th to 90th percentile, and tempo stays flat across the night. The most-viewed track is Carry on Wayward Son by Kansas, with 196,697,380 views, and Kansas has the highest summed video views at 196,697,380. There are 72 different artists, with three sharing the top count of 3 tracks, including Motorpsycho, Deep Purple, and Ozric Tentacles. The mood is angry at 46% and tender at 26%, and the order does not follow year, tempo, or energy.

Review: Clean. Kansas as summed-views leader is right. Arc right.

**qwen3:4b-instruct, sample 2.** Arc: tempo stays flat, energy falls. Time: 23.7 s.

> The playlist has 99 tracks, spanning from 1966 to 2026 with a median year of 2000. The 1970s have the largest share of tracks at 25%, and no single genre reaches half the tracks, with progressive rock at 34%, alternative rock at 19%, and psychedelic rock at 6%. Median tempo is 123 BPM, with 96 to 162 BPM covering the 10th to 90th percentile, and tempo remains flat across the night while energy falls. Kansas has the most-viewed track with 196,697,380 views, and the sum of its video views is highest at 196,697,380. The top count is 3 tracks, shared by Motorpsycho, Deep Purple and Ozric Tentacles, and there are 72 different artists. Mood is mostly angry at 46%, with tender at 26%.

Review: Clean. Arc right.

**llama3.2:3b, sample 1.** Arc: Building to a climax. Time: 7.7 s.

> The playlist features 99 tracks spanning 60 years, with 25% of tracks from the 1970s. The tempo remains constant throughout, influenced by a mix of 46% angry and 26% tender moods. The top three tracks are shared by three artists, with the most-viewed track being Carry on Wayward Son by Kansas.

Review: "Spanning 60 years" is correct arithmetic (1966 to 2026) but not a claim line, so the number check flags it. Wrong: "top three tracks shared by three artists" (it is the artist count). Arc "Building to a climax" is wrong. (number check flags 60)

**llama3.2:3b, sample 2.** Arc: Decline. Time: 4.2 s.

> The playlist features 99 tracks spanning 1966 to 2026, with a median tempo of 123 BPM. The energy levels decrease throughout the night. The tracks are ordered randomly.

Review: "Ordered randomly" goes beyond the claim. Arc "Decline" right.

**hermes3:3b, sample 1.** Arc: A slow and steady journey through the night's playlist, with a consistent tempo and a gradually diminishing energy level.. Time: 8.5 s.

> The playlist contains 99 tracks, primarily featuring 1970s progressive rock and alternative rock with a diverse range of years from 1966 to 2026. The median tempo is 123 BPM with a range of 96 to 162 BPM, and the energy level decreases throughout the night.

Review: Wrong: "primarily featuring 1970s progressive rock" joins the decade (25%) to the genre (34%). Arc right.

**hermes3:3b, sample 2.** Arc: A slow-burning, tender progressive rock journey through the decades. Time: 8.7 s.

> The playlist contains 99 tracks, mostly featuring 1970s progressive rock and alternative rock with 25% tracks from the 1970s. The median tempo is 123 BPM with a range of 96 to 162 BPM. The playlist has 72 artists, with Kansas having the most-viewed YouTube video for their track 'Carry on Wayward Son', which has garnered 196,697,380 views.

Review: Same conflation ("mostly featuring 1970s progressive rock"). "Tender progressive rock journey" invents a mood. Arc "slow-burning, tender" is not supported.

**ministral-3:3b, sample 1.** Arc: Smooth tempo, shifting anger. Time: 16.9 s.

> The playlist features **99 tracks** spanning from **1966 to 2026**, with a **median year of 2000**. The 1970s hold **25% of the tracks**, while no single genre reaches **half** of the collection, with **progressive rock** at **34%** and **angry** or **tender** moods dominating at **46%** and **26%** respectively. The energy **falls** as the night progresses, and the tempo remains **flat** across the session.

Review: Overstated: "angry or tender moods dominating" (46% and 26%). Figures right. Markdown bold.

**ministral-3:3b, sample 2.** Arc: dramatic descent into raw energy. Time: 13.0 s.

> The playlist spans **99 tracks** from **1966 to 2026**, with a median year of **2000**. The **1970s** contribute the **largest share** of tracks at **25%**, while **progressive rock** makes up **34%** of the top tags, but no single genre exceeds half the selection. The energy **falls** across the night, though tempo remains **flat** at a median of **123 BPM** (ranging from **96 to 162 BPM** per the 10th–90th percentiles).

Review: Figures right. Arc "dramatic descent into raw energy" is a flourish. Markdown bold.

**qwen2.5:3b, sample 1.** Arc: The night starts with a mix of classic rock from the 1970s and progresses through various genres, ending with a balanced mix of angry and tender moods to keep the energy level consistent and engaging for the audience.. Time: 17.5 s.

> Our karaoke playlist spans from 1966 to 2026, with a mix of various decades and genres, ensuring a diverse selection that caters to a wide range of tastes. The playlist features tracks from the 1970s with the largest share, maintaining a steady tempo of 123 BPM throughout the night, and covers progressive rock, alternative rock, and psychedelic rock. The energy and mood of the tracks are balanced, with a mix of angry and tender moods, making it suitable for a night that moves with a moderate to high energy, depending on the genre and mood of the songs.

Review: Invented: "classic rock from the 1970s", "ending with a balanced mix", "moderate to high energy". None is in the claims.

**qwen2.5:3b, sample 2.** Arc: The night will start with a mix of classic and contemporary music, gradually shifting towards more experimental and alternative genres as the night progresses, culminating in a tender mood with a few tender tracks.. Time: 10.5 s.

> Our playlist spans a wide range of years from 1966 to 2026, with the 1970s accounting for the most tracks at 25%. With a median tempo of 123 BPM, the playlist maintains a consistent energy throughout the night, making it perfect for a night of diverse music and mood. The playlist features progressive rock, alternative rock, and psychedelic rock, with no single genre comprising more than 50% of the tracks.

Review: Invented: "gradually shifting towards experimental", "culminating in a tender mood". Wrong: "consistent energy" (energy falls). The 50% is a correct restatement of "no single genre reaches half". (number check flags 50%)

## Computed arc and song spotlight (v3, text reviewed)

The arc is no longer written by the model. Code computes it from the tempo and energy series and the dominant mood early vs late, and the model writes only the description. The spotlight is new: song-level movement from each track's mood timeline. Each example below is a template filled from the data, not model text. The lyric line is the last timed line before the track's biggest mood turn.

Examples from the two lists (computed, no model text):

- Decade: 1970s, journey: Sheep by Pink Floyd swings between sad and angry, with 6 mood swings (biggest turn at 1:40, sad to angry). Lyric at 1:42: "Harmlessly passing your time in the grassland away".
- Decade: 1970s, borderline: Don't Stop 'Til You Get Enough by Michael Jackson sits on the line between two moods for 100% of its length, so its mood label is debatable.
- Decade: 1970s, saddest: Nature's Way by Spirit is the saddest track, 100% sad.
- Genre: Progressive Rock, journey: House That I Used To Live In by Frank Zappa - 08 - A Little swings between tender and happy, with 13 mood swings (biggest turn at 13:20, angry to tender). The title is a data problem: the track name has the album number and a fragment in it, to be cleaned.
- Genre: Progressive Rock, borderline: Prison Sex by TOOL sits on the line between two moods for 100% of its length.
- Genre: Progressive Rock, saddest: Die Entscheidung by Faust is the saddest track, 100% sad.

Notes on these: a 100% borderline or 100% sad track says the mood classifier has no firm label for it, so the sentence says so. The swing counts come from the mood timeline's thresholds (a mood must hold for three 30-second windows), and they are a measurement, not a verdict on the song.

Benchmark v3: the same two lists, five models, two samples, description only, computed arc. Balanced profile on both runs (v1 and v3), so timings compare. Raw output: `writeup_bench_v3.json` in the scratch folder. Every output read against the claim lines. AI-generated; not for publication without review.

| model | description median, v1 facts (balanced) | v3 claims (balanced) | outputs with a wrong claim (of 4) |
|---|---|---|---|
| qwen3:4b-instruct | 50.9 s | 39.4 s (range 25.3 to 57.2) | 0 |
| llama3.2:3b | 25.2 s | 10.9 s (range 7.0 to 17.0) | 2 |
| hermes3:3b | 35.1 s | 12.6 s (range 9.2 to 43.3) | 4 |
| ministral-3:3b | 30.7 s | 16.4 s (range 7.0 to 33.8) | 0 |
| qwen2.5:3b | 31.2 s | 24.1 s (range 15.6 to 35.4) | 2 |

The number check flagged four outputs. Two were real errors (75% and 2006 from hermes3:3b), two were correct figures it did not recognise (2.1 billion and 50%). The wrong claims above are not numbers ("majority", "top three tracks", who is the top artist), so the check cannot see them; those were found by reading.

Reading the outputs: with the arc now fixed in code, the models' descriptions stay close to the claim list. qwen3:4b-instruct reads closest to a note; the others mostly re-list the claims. The arc errors from v2 are gone (all 20 outputs state the computed arc).

#### Decade: 1970s

**qwen3:4b-instruct, sample 1.** Time: 26.5 s.

> The playlist has 99 tracks. Years run from 1970 to 1979, median 1976. A majority (100%) of tracks are from the 1970s. Median tempo 123 BPM; 10th to 90th percentile 92 to 152 BPM. Energy falls, the tempo stays flat, the dominant mood goes from angry early to happy late. The order does not follow year, tempo or energy. Top tags: progressive rock 12%, rock 11%, hard rock 8%. No single genre reaches half the tracks. Mood: happy 37%, angry  34%. 85 different artists. The top count is 2 tracks, shared by Michael Jackson, Bee Gees, Frank Zappa, Pink Floyd and Kiss. The most-viewed track is Bohemian Rhapsody by Queen, 2,129,048,516 views of its YouTube video. Summed video views of its tracks are highest for Queen, 2,129,048,516.

Review: Clean. Long: reads close to the claim list. Arc right.

**qwen3:4b-instruct, sample 2.** Time: 25.3 s.

> The playlist has 99 tracks. Years run from 1970 to 1979, median 1976. A majority (100%) of tracks are from the 1970s. Median tempo 123 BPM; 10th to 90th percentile 92 to 152 BPM. Energy falls, the tempo stays flat, the dominant mood goes from angry early to happy late. The order does not follow year, tempo or energy. Top tags: progressive rock 12%, rock 11%, hard rock 8%. No single genre reaches half the tracks. Mood: happy 37%, angry  34%. 85 different artists. The top count is 2 tracks, shared by Michael Jackson, Bee Gees, Frank Zappa, Pink Floyd and Kiss. The most-viewed track is Bohemian Rhapsody by Queen, 2,129,048,516 views of its YouTube video. Summed video views of its tracks are highest for Queen, 2,129,048,516.

Review: Clean. Arc right.

**llama3.2:3b, sample 1.** Time: 9.0 s.

> The playlist has 99 tracks. The median tempo is 123 BPM. The most-viewed track is Bohemian Rhapsody by Queen with 2,129,048,516 YouTube views.

Review: Clean but thin: no genre, no mood.

**llama3.2:3b, sample 2.** Time: 7.0 s.

> The playlist features 99 tracks, with 100% from the 1970s, and a median tempo of 123 BPM. The mood shifts from angry to happy, with 37% happy and 34% angry. The top artists include 85 different artists, with Queen's Bohemian Rhapsody having the most views, 2,129,048,516, and sharing the top spot with 2 tracks.

Review: Wrong: "the top artists include 85 different artists" and "sharing the top spot with 2 tracks" garble two claims.

**hermes3:3b, sample 1.** Time: 9.2 s.

> The karaoke playlist contains 99 tracks entirely from the 1970s decade, with a median year of 1976. A majority of these tracks feature a mood that shifts from angry early to happy late, with a flat tempo ranging from 92 to 152 BPM.

Review: Wrong: "a majority of these tracks feature a mood that shifts" (no mood is a majority).

**hermes3:3b, sample 2.** Time: 10.6 s.

> The karaoke playlist contains 99 tracks entirely from the 1970s decade, with a median year of 1976. A majority of these tracks feature a happy mood (37%) and an angry temper (34%), with a tempo ranging from 92 to 152 BPM. The tracks are ordered without following the year, tempo or energy, with a top tag distribution of progressive rock (12%), rock (11%), and hard rock (8%). The playlist's most-viewed YouTube video is for 'Bohemian Rhapsody' by Queen, with 2,129,048,516 views, with Queen being the artist with the highest viewed tracks overall.

Review: Wrong: "a majority of these tracks feature a happy mood (37%) and an angry temper (34%)".

**ministral-3:3b, sample 1.** Time: 11.9 s.

> This playlist features 99 tracks spanning the 1970s with a median year of 1976. The songs range from 92 to 152 BPM, with no strict order by year, tempo, or energy, and the mood shifts from angry to happy across the selection.

Review: Clean, thin.

**ministral-3:3b, sample 2.** Time: 7.0 s.

> This playlist includes **99 tracks** spanning **1970 to 1979**, with a **median year of 1976**. The tracks are **100%** from the **1970s**, though the order does not follow year, tempo, or energy progression, shifting from **angry early** to **happy late**.

Review: Clean. Markdown bold.

**qwen2.5:3b, sample 1.** Time: 17.9 s.

> The karaoke playlist contains 99 tracks spanning from 1970 to 1979 with a median year of 1976. The playlist is dominated by tracks from the 1970s, with a tempo ranging from 92 to 152 BPM, and an energy that shifts from angry in the early tracks to happy in the later ones. The playlist does not follow a chronological order and features a variety of genres including progressive rock, rock, and hard rock, with no single genre comprising more than 50% of the playlist. The mood of the playlist is predominantly happy with 37% of tracks falling into this category, while 34% are angry. The playlist includes videos from 85 different artists, with Queen's 'Bohemian Rhapsody' being the most-viewed track with over 2.1 billion views.

Review: Overstated: "predominantly happy with 37%". "2.1 billion" is a correct rounding of 2,129,048,516 (the number check flags it). (number check flags 50%, 2.1)

**qwen2.5:3b, sample 2.** Time: 15.6 s.

> The karaoke playlist contains 99 tracks, spanning from 1970 to 1979 with 1976 being the median year. The majority (100%) of these tracks are from the 1970s, with a tempo ranging from 92 to 152 BPM and an energy that starts off angry and ends up happy. The playlist's order does not follow a chronological sequence of years, tempo, or energy levels. Progressive rock and rock genres dominate, each accounting for 12% and 11% of the tracks respectively, with no single genre reaching half the tracks. The top 2 tracks, shared by Michael Jackson, Bee Gees, Frank Zappa, Pink Floyd, and Kiss, have the highest combined YouTube video views of 2,129,048,516. Queen's 'Bohemian Rhapsody' leads with the most views, totaling 2,129,048,516 for its YouTube video.

Review: Wrong: "the top 2 tracks, shared by Michael Jackson, Bee Gees ... have the highest combined views of 2,129,048,516" (that is Queen's track). Overstated: "progressive rock and rock dominate".

#### Genre: Progressive Rock

**qwen3:4b-instruct, sample 1.** Time: 57.2 s.

> The playlist has 99 tracks. Years run from 1966 to 2026, median 2000. The 1970s have the largest share of tracks, 25%. Median tempo 123 BPM; 10th to 90th percentile 96 to 162 BPM. Energy falls, the tempo stays flat, the dominant mood goes from angry early to tender late. The order does not follow year, tempo or energy. Top tags: progressive rock 34%, alternative rock 19%, psychedelic rock 6%. No single genre reaches half the tracks. Mood: angry 46%, tender 26%. 72 different artists. The top count is 3 tracks, shared by Motorpsycho, Deep Purple and Ozric Tentacles. The most-viewed track is Carry on Wayward Son by Kansas, 196,697,380 views of its YouTube video. Summed video views of its tracks are highest for Kansas, 196,697,380.

Review: Clean. Arc right.

**qwen3:4b-instruct, sample 2.** Time: 52.2 s.

> The playlist has 99 tracks. Years run from 1966 to 2026, median 2000. The 1970s have the largest share of tracks, 25%. Median tempo 123 BPM; 10th to 90th percentile 96 to 162 BPM. Energy falls, the tempo stays flat, the dominant mood goes from angry early to tender late. The order does not follow year, tempo or energy. Top tags: progressive rock 34%, alternative rock 19%, psychedelic rock 6%. No single genre reaches half the tracks. Mood: angry 46%, tender 26%. 72 different artists. The top count is 3 tracks, shared by Motorpsycho, Deep Purple and Ozric Tentacles. The most-viewed track is Carry on Wayward Son by Kansas, 196,697,380 views of its YouTube video. Summed video views of its tracks are highest for Kansas, 196,697,380.

Review: Clean. Arc right.

**llama3.2:3b, sample 1.** Time: 17.0 s.

> The playlist features 99 tracks spanning from 1966 to 2026, with the 1970s accounting for the largest share of tracks. The tempo of the tracks ranges from 96 to 162 BPM, with a median tempo of 123 BPM. The top three tracks are shared by three artists, with the most-viewed track, Carry on Wayward Son by Kansas, having 196,697,380 views on YouTube.

Review: Wrong: "the top three tracks are shared by three artists" (it is the artist count, not tracks).

**llama3.2:3b, sample 2.** Time: 12.9 s.

> The playlist has 99 tracks. The 1970s have the largest share of tracks, 25%. The top tags are progressive rock and alternative rock, with 34% and 19% respectively. The most-viewed track is Carry on Wayward Son by Kansas, with 196,697,380 views of its YouTube video.

Review: Clean.

**hermes3:3b, sample 1.** Time: 14.6 s.

> The karaoke playlist contains 99 tracks, 75% of which are from the 1970s. Viewers will find 99 tracks with tempos between 96 and 162 BPM, as the energy level decreases while the tempo remains steady, resulting in an angry mood of 46% and a tender mood of 26%.

Review: Wrong: "75% of which are from the 1970s" (25%; the number check flags it). Garbled: "Viewers will find 99 tracks". (number check flags 75%)

**hermes3:3b, sample 2.** Time: 43.3 s.

> The karaoke playlist contains 99 tracks, all spanning from 1966 to 2006 (median year 2000) ( 99, 1966-2006, 2000 ) with the 1970s comprising the largest share of tracks at 25%. The tempo remains consistent at a median of 123 BPM, with a range of 96 to 162 BPM ( 3 ) over the tracks. The energy levels decrease while the tempo remains flat, with the dominant mood shifting from angry early to tender late. The tracks are ordered without considering year, tempo or energy. Progressive rock (34%), alternative rock (19%), and psychedelic rock (6%) are the top tags in the playlist, with no single genre accounting for half the tracks. The mood of the playlist is predominantly angry (46%) and tender (26%), with 72 different artists featured. The top count of tracks is 3, shared by Motorpsycho, Deep Purple, and Ozric Tentacles. The track Carry on Wayward Son by Kansas has the highest number of YouTube video views, with 196,697,380 views. Kansas is also the artist with the highest total video views of its tracks.

Review: Wrong: "spanning from 1966 to 2006" (2026; the check flags it). Stray "( 99, 1966-2006, 2000 ) ( 3 )". (number check flags 2006, 2006)

**ministral-3:3b, sample 1.** Time: 33.8 s.

> [The playlist has **99 tracks** spanning **1966 to 2026**, with a **median year of 2000**.] The **1970s account for the **largest share of tracks, at 25%**—no single genre exceeds half of the songs, and mood shifts from **angry (46%) early to tender (26%) late**, while tempo remains **flat (median 123 BPM)** across the selection. The top 3 most-repeated artists are **Motorpsycho, Deep Purple, and Ozric Tentacles**, each with **3 tracks** on the list.

Review: Broken markup: an open bracket and unclosed bold. Otherwise right.

**ministral-3:3b, sample 2.** Time: 21.0 s.

> This playlist features **99 tracks** spanning **1966 to 2026**, with the median year being **2000**. The **1970s** hold **25% of the tracks**, and genres like progressive rock (**34%**) and alternative rock (**19%**) dominate, with no single genre exceeding half the selection. The mood shifts from **angry (46%)** early on to **tender (26%)** later, while the order avoids chronological, tempo, or energy-based arrangements.

Review: Overstated: "progressive rock and alternative rock dominate". Otherwise right.

**qwen2.5:3b, sample 1.** Time: 35.4 s.

> The karaoke playlist contains 99 tracks spanning from 1966 to 2026, with the 1970s accounting for the largest share at 25%. The playlist's tempo ranges from 96 to 162 BPM, with a median of 123 BPM. The energy and mood trends show a decline from angry early to tender late, despite the playlist not following a chronological order. Progressive rock and alternative rock are the most popular genres, with progressive rock making up 34% of the playlist. No single genre comprises more than half of the playlist. Motorpsycho, Deep Purple, and Ozric Tentacles have the highest number of tracks, with three tracks shared among them. The most-viewed track is Carry on Wayward Son by Kansas, with 196,697,380 views of its YouTube video.

Review: Overstated: "the most popular genres". Otherwise right.

**qwen2.5:3b, sample 2.** Time: 30.3 s.

> The karaoke playlist includes 99 tracks spanning from 1966 to 2026 with the 1970s having the largest share, 25%. The playlist has a median tempo of 123 BPM, with a tempo range from 96 to 162 BPM. The energy trend starts as angry in the early 1970s and transitions to tender by the late 2000s. The playlist does not follow a chronological order and features tracks from progressive rock, alternative rock, and psychedelic rock. No single genre represents more than 50% of the playlist. The top count of tracks shared by three artists: Motorpsycho, Deep Purple, and Ozric Tentacles. The most-viewed track is 'Carry On Wayward Son' by Kansas, with 196,697,380 views of its YouTube video.

Review: Wrong: "the energy trend starts as angry in the early 1970s and transitions to tender by the late 2000s" (the claims give no years for early and late). (number check flags 50%)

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
