# Horror Game Lighting Research Report: Wide-Key vs. Small-Pool Convention

**Research question:** Is the convention for "reads as horror" lighting in games a **wide key** (one dominant light, broad graduated falloff, periphery fades gradually) or a **small isolated pool / void-framing** look (near-total blackness, hard-edged small pools, most of frame true black)? Does this differ for fixed-camera vs. free/player-controlled camera?

---

## 1. Direct evidence for the SMALL-POOL / high-contrast convention

**Dead Space Remake (Motive Studio, 2023)** — the most direct, explicit statement found:
> "We have a strong element of light and shadow in the game. So, the player feels like they're moving from **one limited lit-up area to the next**, and that the shadowed areas in between are dangerous." — Michael Yeomans, Lead Lighting Artist, EA "Inside Dead Space #4: The Intensity Director" (ea.com/en-ca/ea-play-live/news/inside-dead-space-4-the-intensity-director)

Crucially, Motive's own postmortem interview describes an explicit *failed experiment* with going too dark/too small:
> "If all the lights were off and the player was forced to use their torch to navigate, they could still barely see a thing, which seemed **less immersive**. The solution was to be more strategic. 'Maybe not all the lights go off here,' Campos-Oriola says, 'or maybe there's a window or whatever.'" — Roman Campos-Oriola, Creative Director, GamesRadar+, "We want you to feel like it's the game you remember playing" (gamesradar.com/games/...system-shock-and-dead-space-devs-on-the-art-of-the-remake/)

This is an important nuance: the *baseline* convention is small pools of light separated by dangerous dark negative space, but the devs found that pushing it to **near-total blackness** (true void-framing) actively *hurt* immersion and playability — they had to walk it back with partial ambient fill (windows, residual light) rather than pure black.

**Resident Evil 2 Remake (Capcom, 2019)** — critical analysis supports small-pool/flashlight-dominant lighting as the horror read, in a free/explorable third-person camera:
> "The primary source of light comes from the player's flashlight. This forced limitation on the player's vision is a powerful mechanic, one that induces an onslaught of claustrophobic uncertainty... So sharp are contrasting shadows that illuminating one thing can mean concealing another." — Gerard Howard III, Variety, "The Influence of Pixar, Power of Lighting in 'Resident Evil 2'" (variety.com/2019/gaming/opinion/the-influence-of-pixar-power-of-lighting-in-resident-evil-2-1203130016/)

**Amnesia: The Dark Descent (Frictional Games, 2010)** — Thomas Grip's own dev blog ties light-pool size to *room size*, not a fixed universal convention:
> "The appropriate amount of light also depends on the type of environment... If the environment is very large, then it might need to be brighter, whereas smaller rooms, where it is easier to navigate, can be darker. Added to this the player is usually equipped with some kind of lantern or flashlight to help illuminate." — Thomas Grip, Frictional Games blog, "The struggle between Light and Dark" (frictionalgames.com/2009-11-the-struggle-between-light-and-dark/)

Grip also explicitly credits **Silent Hill 1**'s fog-based darkness (effectively a small-radius light bubble with fog swallowing everything past it) as a reference technique:
> "Another trick is to add 'fog' that gets blacker the longer the distance and this gives the darkness a more thick and oppressive feel. This was used to great effect in the first Silent Hill game." — same source.

**Capcom, RE Village GDC 2021 talk** (Yixiong Gong, Hitoshi Mishima, Morimasa Sato, Tomonori Takano — GDC Vault session "'Resident Evil Village': Our Approach to Game Design, Art Direction, and Graphics," gdcvault.com/play/1027542) — Art Director Tomonori Takano's own framing, as reported in Famitsu's GDC coverage and corroborated by a French fan-translation (biohazardfrance.net/index.php?article=conference-resident-evil-village-a-la-gdc-2021):
> "Horror games typically focus on graphics meant to scare the player — in other words, the visuals often focus on **dark lighting**. But with [Resident Evil] Village we wanted richer graphics, so we focused on **mid-range lighting** instead [departing from the series' RE7 horror-lighting norm]."

This is significant: Capcom's own art director states, as a studio-level generalization, that the horror-genre *norm* is dark-focused lighting, and that Village's shift toward broader/brighter mid-tone lighting was a **deliberate departure** from that convention — made specifically to soften the horror in favor of a "beautiful yet terrifying" tone, i.e., moving away from pure horror read. This is strong evidence that **dark/contained, not wide/bright, is treated by Capcom itself as the default "horror" signifier**, and that widening the lighting is a known lever for *reducing* horror intensity.

---

## 2. Evidence that total blackness / "small pool" taken to the extreme backfires

- Dead Space Remake team found literal near-total blackness ("you could still barely see a thing") read as **broken/unimmersive**, not scary — they re-added ambient fill. (GamesRadar+, cited above.)
- Thomas Grip (Frictional) explicitly warns: "one cannot just turn off the lights and hope to make a scary game. The player still needs to be able to see something, as watching a pitch black image is not all that exciting." (frictionalgames.com/2009-11-the-struggle-between-light-and-dark/)

**Synthesis of 1+2:** The real convention praised across these sources is not "near-total blackness with tiny hard pools" but **high local contrast with a dominant, limited-radius source** (flashlight/lantern/sconce) where the falloff is sharp enough to create directional uncertainty, but *not* so extreme that most of the frame is unreadable void. The "small pool" language should be understood as "limited lit-up area with dangerous dark negative space nearby," not literal void-framing.

---

## 3. Evidence pointing toward wider/graduated lighting for richer, less schlocky horror

- Capcom's own RE Village statement above shows that widening/brightening the key is a conscious technique for making a game feel **less purely-horror** and more "beautiful yet terrifying" — i.e. wide-key is associated with a *different*, softer dread register, not absent of horror but less visceral/claustrophobic.
- The Variety RE2 piece draws a direct comparison to Pixar's lighting philosophy (citing Pixar DP Danielle Feinberg's "we tether ourselves with science" quote) to argue RE2's lighting works because it's *physically grounded and motivated* (sconces, flashlight falloff) rather than because of raw darkness per se — supporting that **motivated, graduated falloff integrated with physical light sources** (not abstract black voids) is what reads as high-quality horror lighting, independent of pool size.

---

## 4. Fixed camera vs. free/explorable camera — does the convention differ?

Yes, and this is well evidenced:

**Classic fixed-camera Resident Evil / Silent Hill 2 (original):** lighting is baked per shot, composed like film cinematography — because the camera angle is known in advance, artists can guarantee a flashlight or key light reads correctly from that one framing. Small, hard-edged pools work well here because there's no risk of the "wrong" angle exposing the trick (no unlit geometry suddenly entering frame because the camera never moves).

**Silent Hill 2 Remake (Bloober Team, 2024) — switching to a free third-person camera required re-solving the lighting/hiding problem:**
> "Compensating for the new third-person camera introduced a lot of changes that need to be addressed for level design," which meant that the developers needed to find creative ways to **hide enemies in the environment using light, darkness, objects and fog** to keep players on edge. — Bloober Team developer interview, TheGamer, "Silent Hill 2 Remake Bloober Team Interview" (thegamer.com/silent-hill-2-remake-bloober-team-interview-struggles-backlash-positive-reviews/); corroborated by GamingBible's near-identical quote (gamingbible.com/features/silent-hill-2-remake-developer-interview-398071-20240816)

This is the clearest sourced statement on the fixed-vs-free distinction: moving from a (semi-)fixed to a free, player-controlled camera **forced new lighting/hiding logic**, because a single pre-composed pool of light can no longer guarantee concealment or scares from every angle the player might look. For a free camera, designers need lighting that reads as frightening and hides threats from *multiple* potential viewpoints, not one framed shot — which pushes toward systemic rules (volumetric fog, dynamic shadows, radius-based falloff tied to the player/light source) rather than hand-placed single-shot compositions.

**Alien: Isolation (Creative Assembly, 2014)** is the strongest case study for free-camera (first-person, fully explorable) horror lighting built as a *real-time system*, not composed shots:
> "We created a dynamic lighting system with real-time radiosity so that we could alter the lighting at any given point and still keep a high degree of realism... It's quite spectacular where it bounces light around the world in real time. And nothing's pre-baked." — Clive Lindop/Creative Assembly team (name attribution per Noclip transcript), Noclip Documentary, "The Design of Alien: Isolation" (youtube.com/watch?v=wNIfQzAOKT4)

This matters for the fixed/free distinction: because the player can look anywhere at any time, Creative Assembly had to build fully dynamic, non-baked lighting (flickering, spinning, on/off lights) rather than pre-composed hero shots — the opposite of the classic RE/SH fixed-camera approach where lighting could be baked per angle. The game's own emergency-lighting sequence is explicitly described as designed around disorientation across a moving viewpoint, not a single frame:
> "The emergency lighting state in San Cristobal was great fun to produce – the asynchronous patterns of the rolling lightings and strobes, supported by the audio, created a really disarming sense of chaos, disorienting the player, and heightening the tension." — IGN, "Alien: Isolation's Terrifying Introduction to the Perfect Predator – Art of the Level" (in.ign.com/alien-isolation/183069/feature/...)

**Dead Space (free, over-the-shoulder 3rd person camera)** reinforces the same "systemic, not single-shot" requirement — the "Intensity Director" dynamically times lighting-state changes (lights flickering/going out) per room as the player moves through it, because there's no fixed shot to pre-light:
> "It's a content organization, spawning, and pacing control system... Different elements, like audio or lighting changes, fog or steam, enemy spawns — all combined together in layers to create encounters that feel like hand-made situations [despite being procedural]." — Dan Kim, Senior Systems Designer, EA "Inside Dead Space #4" (cited above)

---

## 5. Verdict

**It depends on camera type and on which axis of "horror" you're optimizing — but the dominant, most-cited convention across both fixed- and free-camera praised games is high-contrast, motivated, limited-radius lighting (small-to-medium "pools" with sharp fall-off into darkness), not a wide, evenly-graduated key.** The wide-key look is a real, sourced technique, but it is explicitly associated (by Capcom's own RE Village GDC talk) with **dialing horror intensity down**, not up — it's used when a studio wants "beautiful yet terrifying" over visceral survival-horror dread.

Camera type changes *how* the small-pool convention must be implemented, not whether it's used:
- **Fixed camera** (classic RE, SH1-era): pools can be hand-composed per shot, like cinematography; darkness outside the pool is safe to leave unlit because the camera will never reveal it was never lit.
- **Free/explorable camera** (RE2make, Alien: Isolation, Dead Space remake, SH2 remake): the "pool" convention must be re-implemented as a **dynamic, player-relative system** (flashlight/lantern that follows the player, radiosity/GI that recomputes in real time, fog volumes, scripted light-state events) because any angle might be viewed. Multiple sources (Bloober/SH2 remake interview, Creative Assembly/Alien Isolation documentary, Motive/Dead Space "Intensity Director") independently confirm that free-camera horror lighting requires systemic/dynamic solutions, not single hero-shot composition.
- Taken to a literal extreme — near-total blackness, truly void-framed — **both Frictional Games (Amnesia) and Motive (Dead Space remake) report this backfires**: it stops being scary and starts being merely unreadable/frustrating. The working convention is "a dominant, sharply-falling-off local light source with real, dangerous darkness nearby," calibrated so the player can always see *something* to navigate and be scared by, not a literal void.

For Eran's specific flashlight-cone case: the evidence favors keeping a **contained, hard-falloff key (not wide/even)**, but ensuring enough fill/secondary light (sconces, windows, emissive props) that the frame doesn't collapse into unreadable blackness — which is exactly the failure mode Motive hit and fixed, and precisely why pure "small-pool" felt like "a flashlight" when done without any fill: a flashlight-only cone *with zero ambient/secondary fill* is the under-art-directed version of the convention, not the convention itself.

---

## 6. Concrete, named techniques (not generic adjectives)

1. **Key-to-fill ratio extremity with motivated fill, not zero fill** — Dead Space remake's fix for "too dark/unreadable": add windows, residual emissives, or secondary practicals instead of letting ambient hit true black (GamesRadar+, Campos-Oriola quote above).
2. **Rim/outline lighting on threats in dark passages** — Frictional's HPL2 engine added a rim-light shader specifically so Amnesia's monster silhouette would read in near-dark corridors: "a rim lighting algorithm that made the creature's outline light up when in dark areas... the player could suddenly get a glimpse of disturbing silhouette." (frictionalgames.com/2011-03-birth-of-a-monster-part-4-its-alive/)
3. **Light-box masking to prevent bleed between rooms** (keeps adjacent "pools" from merging into one wide field) — Frictional's "Light Masking" tech feature: lights cut off by a box volume instead of true shadow casting, cheaper than shadows but preserves separation between lit pockets. (frictionalgames.com/2010-11-tech-feature-light-masking/)
4. **Player-relative dynamic/non-baked lighting (real-time radiosity/GI)** for free-camera games, since no single baked composition survives arbitrary viewing angles — Alien: Isolation's real-time radiosity system (Noclip documentary, cited above).
5. **Scripted/stochastic light-state events tied to a pacing system** ("Intensity Director") rather than static per-room light levels — Dead Space remake's system drives flicker/failure events per room dynamically based on tension pacing (EA "Inside Dead Space #4," cited above).
6. **Darkness-density fog with distance-based blackening** rather than relying on light falloff alone — Silent Hill 1's technique, cited approvingly by Frictional Games as effective for "a more thick and oppressive feel" and for enemies appearing to emerge from the dark ahead of the player (frictionalgames.com/2009-11-the-struggle-between-light-and-dark/).
7. **Room-size-adaptive brightness** — larger spaces get proportionally more ambient light than small corridors, per Frictional's own design rule, rather than one global darkness level (same source).
8. **Calibration/gamma test screen for the player** to normalize perceived contrast across monitors — Frictional explicitly built this into Amnesia because "darkness is subjective" and uncalibrated setups make pools either unreadable or too bright to scare (same source).
9. **Mid-tone/neutral-focused lighting layout as a deliberate horror-softening lever** — Capcom's RE Village GDC 2021 talk: shifting the lighting layout toward neutral mid-range tones (vs. RE7's darker focus) was a named technique to make the game "beautiful yet terrifying" rather than purely visceral-horror (GDC Vault session 1027542; Famitsu/biohazardfrance summary).
4. (continued numbering) **Camera-type-driven hiding logic redesign** — when moving from fixed to free camera, redesign concealment to use light/dark/fog/object occlusion systemically rather than per-shot composition, per Bloober Team's SH2 remake interview (thegamer.com, cited above).

---

## Source list (all cited inline above)

1. EA, "Inside Dead Space #4: The Intensity Director" — ea.com/en-ca/ea-play-live/news/inside-dead-space-4-the-intensity-director
2. GamesRadar+, "We want you to feel like it's the game you remember playing": System Shock and Dead Space devs on the art of the remake — gamesradar.com
3. Variety, Gerard Howard III, "The Influence of Pixar, Power of Lighting in 'Resident Evil 2'" — variety.com/2019/gaming/opinion/the-influence-of-pixar-power-of-lighting-in-resident-evil-2-1203130016/
4. Frictional Games blog, Thomas Grip, "The struggle between Light and Dark" (2009) — frictionalgames.com/2009-11-the-struggle-between-light-and-dark/
5. GDC Vault, "'Resident Evil Village': Our Approach to Game Design, Art Direction, and Graphics" — gdcvault.com/play/1027542; secondary reporting: Famitsu (famitsu.com/news/202108/06228484.html) and biohazardfrance.net fan translation
6. TheGamer, "Silent Hill 2 Remake Bloober Team Interview" — thegamer.com/silent-hill-2-remake-bloober-team-interview-struggles-backlash-positive-reviews/; corroborated by GamingBible — gamingbible.com/features/silent-hill-2-remake-developer-interview-398071-20240816
7. Noclip, "The Design of Alien: Isolation" documentary — youtube.com/watch?v=wNIfQzAOKT4
8. IGN, "Alien: Isolation's Terrifying Introduction to the Perfect Predator – Art of the Level" — in.ign.com/alien-isolation/183069/feature/
9. Frictional Games blog, "Birth of a Monster part 4: It's alive!" — frictionalgames.com/2011-03-birth-of-a-monster-part-4-its-alive/
10. Frictional Games blog, "Tech feature: Light Masking" — frictionalgames.com/2010-11-tech-feature-light-masking/
11. GDC Vault, "'Dead Space': Harnessing the Power of Light and Darkness" (Guillaume Goudreault, Motive) — gdcvault.com/play/1029020/-Dead-Space-Harnessing-the

---

## Note on sources I attempted but could not verify/access

- A GDC talk titled "Resident Evil 2" lighting-specific session (separate from the technical D3D12/optimization talk) was not found as a distinct GDC Vault entry; the technical RE2/DMC5 rendering optimization talk (Tanaka/Smith, GDC 2019) exists but is about performance, not art direction — I did not cite it for art-direction claims.
- Outlast (Red Barrels), Darkwood (Acid Wizard), SOMA (Frictional/Thomas Grip), and P.T. analyses were located (postmortem articles, interviews, fan analyses exist) but I could not extract full-text quotes within this session due to a tool backend limitation (web extraction tool was restricted to search-only mode). The search snippets found (gamedeveloper.com "Horror in the Making: How Red Barrels outlasted Outlast," kokutech.com P.T. analysis) look relevant and are worth a follow-up pass if deeper sourcing on those specific titles is needed — I did not use them for quoted claims above since I could not confirm full quote context.
