"""Photos added to a Telegram draft under review must reach its damage list.

A staff draft under review (TELEGRAM_FULL_DETECTION off) is redrafted from
every photo and every word so far each time photos are added (an album,
one photo, image files). flow._carry_over_damage keeps the previous damage
list WHOLE on a redraft whose words are not about the damage -- it was
written for corrections like "the time was 16:45", when the photos had not
changed. It looked only at the reporter's LAST message, so once a
correction had been typed, every later redraft for new photos threw away
what the new photos showed: the draft never got the new damage.

Checked here, through the real handlers, the real draft_and_reply and the
real build_draft, with a fake Gemini whose damage list depends on which
photos it is sent (no AI call):

  1. draft from photos 1-3 -> a correction ("the time was 16:45") -> an
     album whose photos show a new damaged part: the redraft lists it, keeps
     the earlier parts and the corrected time, and the overall severity
     rises with it; the chat summary names it;
  2. the same with one photo on its own, and with the correction sent while
     the album's wait is not over (its own redraft has every photo);
  3. an album with no words in between (no message after the template):
     the new part is listed, the earlier ones kept (section 26);
  4. the reporter's own damage edits stick when a later re-read of the
     photos ignores the words (the fake "stubborn" re-read): "the bonnet is
     not damaged", then new photos (with or without a correction between):
     no bonnet; "also the left wing mirror is broken" (not in any photo),
     then new photos: the mirror is kept; the bonnet taken out and then put
     back by words: kept;
  5. a redraft that failed is not skipped: "the bonnet is not damaged" with
     the AI failing, then a correction: the damage words are still applied
     (the redraft looks at every message since the last draft, not only
     the last one);
  6. a correction with no new photos still keeps the list whole, even when
     the re-read drops a part (the original reason for the carry-over);
  7. the typed details (plate, date/time, type of claim, workshop,
     requested by) win over what the AI reads off the photos even when an
     album captioned "front damage" came before the template (the caption
     used to make the first draft count as a redraft, where the AI's
     reading wins); a photo-only redraft keeps them; a correction typed
     after the template still wins; a template sent again as a photo's
     caption in review wins; the flow with no caption first is unchanged;
  8. photos added (review 2026-12-11, H1): only a part the read saw in a
     NEW photo is added; a "(side undetermined)" part a new photo places is
     placed in place (not if the reporter stated the other side); the
     other side of a listed door is never added, from an old photo or a
     new one; an unlisted part renamed ("rear bumper air vent") is the same
     part, a different one is added;
  9. the overall severity (M1) rises only to the most severe part on the
     list, never to the read's own overall label; a level the reporter set
     ("severity should be minor") is lifted by a part added above it
     (second review L2: never below a part);
 10. removals (M2): a part the reporter's words took out stays out through
     a side tap (damage words) whose re-read lists it again, and through
     later photos; "also the bonnet ..." puts it back; every part removed,
     then photos: only the new photo's part; a part the model dropped on
     its own (its name not in the words) isn't a removal: new photos can
     bring it back;
 11. captions before the first draft (M5), both orders: a caption sent
     BEFORE the typed details can't correct them (the typed plate wins over
     the AI's reading); one sent AFTER them ("sorry plate is TST 9999", a
     photo after the template caption) is a correction the AI applies;
 12. a template line sent as a photo's caption in review ("Vehicle Plate:
     TST 5555") keeps the story typed before (review L2): the next redraft's
     words still have it.
 13. (second review, H1) a template caption in review pins only the fields
     it carries: the plate and time corrected by words before it stay, in
     the draft and in the filed report; its own field is applied; a later
     correction by words still wins over it;
 14. (M1, L3) the other side of a listed part, shown by a NEW photo, is
     added unless the reporter stated Left or Right (as "Left", "Right side",
     "RHS"...): a front impact's second headlamp, a rear one's second tail
     lamp, no side stated; a "(side undetermined)" part with both sides in
     the new photo: one placed in place, the other added; a part the
     reporter took out doesn't block its other side; the side typed in
     Malay ("pintu kiri", "sebelah kanan") is a stated side;
 15. (M2, L5) a part is recorded as taken out only when the words that name
     it say it is out ("fine", "not damaged", "tak rosak"...): a re-read
     dropping a part the words only mention is noise, and a later read or a
     new photo brings it back; "the rear bumper ..." doesn't name a Front
     Bumper taken out;
 16. (L1) unlisted parts whose names differ by one word are two parts;
 17. (L2) only words that SET a level keep the overall severity: a question
     about it doesn't; a level set stays for the parts the reporter had
     seen, and a part added later above it lifts it.
 18. (third review M1) a caption fix in review survives the next message:
     its labelled fields go into the words after the older corrections, so
     the AI reads the latest; the claim type's "Own damage" in them is not
     taken as words about the damage;
 19. (M2, M3) a part the reporter's words named that went after them is
     never re-added from new photos, whatever the words were ("the bonnet
     was like that when I bought it"), nor one whose side the words swapped;
     a part never on the list is, and the chat says "New from your photos";
     words still put a part back;
 20. (L2, L5) "Left/Right" or "kiri/kanan" names both sides: no side stated;
     unlisted names a plural or a space apart are one part;
 21. (round 4 H1) a labelled caption in review with no words typed before
     it keeps every typed detail (the caption's fields go into the words,
     but only the reporter's own messages count as typed after the
     details), and is what is filed; a second labelled caption doesn't end
     the first one's pin;
 22. (round 4 L1) a part the AI dropped on its own on a words turn (not
     named by them) is not blocked: a new photo of it adds it back, and a
     dropped "(side undetermined)" door doesn't block a new photo's Left
     Rear Door;
 23. (round 5 L2) a hyphenated part name ("wing-mirror", "tail-lamp")
     names the part: "the wing-mirror is not damaged" takes it out and a
     new photo doesn't re-add it; "rear-ended" is still no place, and
     "front-left" / "front-right" are still sides.

Found in a real-case test on the staging bot (2026-12-13):

 24. (F1) words typed after the template change only the typed details
     they are about (flow._about_field): "the rear bumper is not damaged"
     keeps the typed plate, date/time, type of claim, workshop and
     requester (it used to hand them all to the AI's photo reading); "the
     plate is actually TST 9999", "it was third party, not own damage" and
     "the time was 16:45" each change their own field, and are filed;
     a part named "number plate" with no plate typed is not about the
     plate. PR #122 review: a plate or date given in words is the
     reporter's from then on, kept when a later read forgets it, and told
     to the AI as a known fact; one taken on cue words alone is not kept
     (M1); story sentences ("the third party car reversed into my rear
     bumper", Malay "tp" for "tapi", "dah claim ke belum") keep the typed
     type of claim (M2); another car's plate in the words isn't the
     vehicle's (L2); the cue words one by one, date and time corrections
     caught and damage sentences ("at the same time", "the boot lid jam",
     "1.50m") not (M3). Round 2: a plate the words deny ("TST 4321 not WXY
     1234"), or two plates ("WXY 1234 is the courtesy car plate, ours is
     ..."), is neither taken nor pinned (M1); "the time was 16:45" and "it
     happened yesterday" stick on later redrafts, a time the words deny
     doesn't (M2); a bare "third party" / "change to third party" / "make
     it own damage" counts, "a third party lorry" doesn't (M3); "the 2nd
     photo", a bare "day", "2/3", "12.30 inches" aren't about the date (L1);
     Round 3: a denial stays in its own clause (it never crosses ".,;:!?"),
     so "wrong plate. TST 9999", "plate salah, TST 9999", "sorry wrong
     plate, TST 9999", "plate number wrong, should be TST 9999", "salah
     plate, sepatutnya TST 9999" and "the plate TST 4321 is wrong, it's TST
     9999" take TST 9999 and pin it; "bay 3", "lot 5", "car 2", "level
     B2" aren't a second plate; "location salah, Tampines" and "wrong
     time, 16:45" are taken and pinned; "it was the third party" and "not
     my fault, third party" count, "it was the third party that hit us"
     doesn't (H1, L4). Round 4: "who pays, third party?" doesn't (a clause
     asking it), and "plate TST 9999 jalan SS2" gives TST 9999 (L4);
 25. (F2) words that firmly say a part the re-read KEPT is out ("the rear
     bumper is not damaged") don't take it off: the chat asks "Take Rear
     Bumper off the list?" [✅ Yes, remove] [No, keep it] after the
     summary (PR #122 round 2: words alone took off "don't remove the rear
     bumper"). Yes takes it off with no AI call, records it as taken out,
     shows the summary again, and lowers the overall severity to the parts
     left unless the reporter set a level (L1); a second tap does nothing;
     saying it's out again keeps it off (third review L4); a new photo of
     it doesn't bring it back. No keeps it and it isn't asked again until new words say so;
     a tap on an earlier draft's question says "That list has changed";
     buttons carry a short round and index, never the part's name (64
     bytes at most); at most 3 questions, each answered on its own. Only
     firm words ask: every phrase both reviews found asks nothing ("not
     damaged, just scratched", "tak rosak teruk", old beside new, "except",
     a question with or without "?", "don't / no need to / jangan / tak
     payah remove", "why remove", "the workshop will remove", photo or
     sticker talk, "misaligned", "plate number ok"), the plain ones in
     English and Malay ask (H1, round 2 H1/L2/L3); "bonet belakang" is the
     Boot Lid (round 2 M4); a part is named by every word of its name, so
     the Rear Bumper Beam, Boot Lid Lock or Left Front Door Glass aren't
     asked about, and "the door" with several doors listed asks nothing
     (H2). Round 3: a Yes edits its question in place to "Removed: Rear
     Bumper" [↩ Undo] and an answer No to "Kept: Rear Bumper", and a
     second tap on an answered question gets "Already answered." (a toast)
     (L1); passing mentions ("the boot lid dent is bigger than the rear
     bumper one", "the rear bumper is fine") keep a part a tap took off
     off, and ↩ Undo puts it back as it was; an Undo on an earlier draft's
     question says "That list has changed" (M1); an index like "²" is no
     index (L2); "take out / take off the rear bumper" asks, "take out the
     rear bumper to fix the sensor" doesn't, and "the rear bumper and boot
     lid are not damaged" asks about both, 3 at most (L3). Round 4: words
     never put back a part a tap took off: words that seem to ("actually
     the rear bumper is damaged, put it back", "put back the rear bumper",
     "jangan buang bumper belakang") ask "Put Rear Bumper back on the
     list?" [✅ Yes, put back] [No, leave it off] -- Yes puts it back where
     it was ("Put back: Rear Bumper"), No leaves it off ("Left off: Rear
     Bumper") -- and "don't put / add it back", "no need to put back",
     "jangan masukkan balik", "keep it off / out of the report", "the
     scratch was there before", "dented last year, not this accident" ask
     nothing (H1); an Undo raises the overall severity only as far as the
     part needs (M1); every tap that changes the list edits the summary
     with the Confirm button in place, its "New from your photos" line
     kept, and sends one new summary only when it can't be edited; a
     question that can't be sent counts as answered No, and the redraft is
     still stored and shown (L1, round 3 nit); "x ok", "not really fine",
     "tak berapa ok", "bukan ok", "never fine" are damage, and "take out
     the rear bumper for painting / to paint / for repair / for respray"
     asks nothing (L2, L3). Round 5: a part held off (a Yes, or "No,
     leave it off") stays out of damaged_parts and the overall severity of
     every later redraft that lists it again -- the summary and what is
     filed don't show it, even when it was the only part -- unless the
     reporter set a level (M1). Round 6: with no part left, the overall
     stays the draft under review's, never the re-read's (L1); it comes
     down only for a held part at or above it, so a re-read listing a
     lesser part taken out again leaves the AI's overall alone (L2); a
     held part a re-read names only in damaged_parts is held too (L3);
 26. (F3) photos added in review with no words typed: the draft under
     review is carried over (a part the fresh read missed is kept, the new
     photo's part added and named as new, and filed), and the AI's input is
     as before: no known facts but the side, the same words.

Found in a real-case test on the staging bot (2026-12-14):

 27. (F4) TELEGRAM_PLATE_FROM_WORDS on (default off): a plate the words
     give is taken from the words when the read doesn't pick it out
     (flow._plate_from_words; the fake's "deaf_plate" read gives back the
     plate it was told, as the model did): "plate salah, TST 9999" and the
     other round-3 phrasings, "my plate is ...", "plat saya ...", or a
     message that is just a plate, or chat with no marks ("PLATE SALAH
     TST9999", "salah taip plate TST 9999": trial prep L1), show TST 9999
     on the first redraft, pinned, told to the next read, filed -- not a
     plate denied or warned about after "salah" / "wrong" ("wrong plate
     not WXY 5678", "salah plate WXY 5678 tu bukan kereta saya": review of
     #126 H1; "wrong plate isnt ...", "photo 2 wrong plate ...": second
     review), which keeps the typed plate; a plate
     alone only with no other vehicle in the reporter's words and no third
     party claim ("a lorry hit our boot lid", then "WXY 5678": trial prep
     M1); only a correction of the
     reporter's own plate or a bare plate is taken (round 2 H1), so a plate
     said any other way -- "check plate ...", "the plate on photo 3 is ...,
     ignore that one", "the car behind, plate ...", "plate ... rammed us",
     "my friend's car plate ...", "parked at bay 3, plate ..." -- keeps the
     typed plate, the AI's way, as before; every PR #122 case still keeps
     the typed plate ("the other car WXY 1234 hit the boot lid", two undenied plates,
     the typed plate said again, "see photo 2", a part, "taman TTD 5"), and
     so do (round 1 H3) another vehicle's plate in English or Malay, a
     plate asked about, the AI's third party's plate, a plate word that is
     the part ("plate holder") or a make or model's ("the BMW 320 badge",
     "reg 2019"), and a read that takes any of those as the car's; a lone
     small letter after the plate is unclear, a capital "A" starting the
     next words is no plate's letter (L2); the newest message wins over a
     read that took an older one's plate; a newer message about another
     car's plate never gives its plate; the read's own value stands, in its
     form, when the words give it;
 28. (F5) TELEGRAM_STORY_CLEAN on (default off): the story ("What
     happened") is cleaned after the AI answers (flow._clean_story): a
     plate known to be the car's under another value (the AI's photo read,
     remembered across reads; a plate the reporter's words replaced)
     becomes the reporter's plate only where it stands for the insured car
     ("the insured vehicle ABC 1234", "the reporter's car (ABC 1234)",
     "kenderaan yang diinsuranskan ...": round 2 M1; never after a plain
     "the vehicle": trial prep M2), a VIN goes with its label, inside
     brackets too (trial prep L1) (by its
     label, or its strict shape in a sentence about a VIN: L1), a sentence
     or clause setting the photo's plate against theirs ("is not correct",
     "does not match", "instead": round 2 H2) or calling theirs
     misreported goes, never rewritten -- never the accident's words, never
     a list's "plate", never a broken fragment left (round 2 M2), never
     emptying the story (H2) -- in the chat,
     the draft and what is filed; the AI's own reading is kept as it said
     it (ai_draft). Every other plate-shaped bit stays (H1): another car's
     with or without "third party" words, a model code, a road; a known
     plate not named as the insured car's ("A white Myvi ABC 1234 hit the
     insured vehicle", "Their car ABC 1234 ..."); the
     third party's plate even when it was the typed one (M1); with no
     plate of the reporter's, the plate the AI read is the case's. Trial
     20 Dec 2026: the insured car named by its make and model right before
     the plate ("The white Honda Vezel bearing registration number ...",
     "a white Honda Vezel bearing plate number ...", "the insured white
     Honda Vezel ...", "The insured Honda Vezel (Plate: ...)", "kereta
     Honda Vezel yang diinsuranskan ...") stands for it, with "another
     vehicle" elsewhere in the clause; never after "by" / "with" / "and",
     in a sentence naming the insured car apart from it, in another
     colour, or as the other car ("another vehicle bearing ...", "the
     third party's Honda Vezel (...)", "TP vehicle ..."). Review of #129
     round 1: a bare "a / the white Honda Vezel ..." only with nothing
     before it naming another party and the car the one hit after it
     (60 other-car wordings as written, also for a draft with no colour or
     the make only; none when the third party's car shares the make or
     model); a sentence that names the reporter's plate already never
     rewritten (35 side-by-side wordings, never "TST 1221 ... TST 1221");
     a ";" or "," in brackets never splits a sentence; a plate rewritten
     changes the plate alone. Round 2: never a name beside "the insured
     car, ..." after "that" / "which" / a collision verb; "was struck",
     "sustained", "was stationary" only with another vehicle named after
     it as what hit it, never with "the reporter" / "the policyholder"
     after it; "involving ..." only after "collision / accident", never a
     hit-and-run (27 more other-car wordings as written). Round 3: "the
     insured car, a <name> (...)" only with the insured car the subject,
     never after a place or role ("The vehicle behind / following the
     insured car, a ..."); "..., the insured vehicle" after the plate only
     after an opening phrase, never "To avoid a ... (...), the insured car
     ..."; no chain after the plate ("... and pushed into ...", "...
     which then hit our car"); "involving ..." never after a collision
     verb; only a vehicle after "by" counts as what hit it; a car named by
     its make and model alone only alone in its story; never a plate a
     list or "vs" goes on after, nor one tied to something else by the
     words after it (25 more other-car wordings and 125 in-doubt
     wordings as written; the trial-2 shape still the reporter's plate).
     Round 4 (F5 parked, the switch off everywhere): a long list of
     commas before "the insured vehicle", or a long run of spaces after a
     plate, is read in one pass (well under 1 s);
 29. (F6) TELEGRAM_KEEP_UNNAMED_PARTS on (default off): on a redraft after
     damage words, a part those words don't name stays when the re-read
     drops it -- off, the re-read's list stands, as before. A part the
     re-read adds is added, on or off ("the trunk is dented too", "the
     side skirt ...", "the left mudguard ...": round 2 M3). With the switch
     on or off alike: "only ...", "nothing else", "the rest", "je", any talk
     of the other parts ("the others are fine", "lain-lain ok", "that's
     all", "other damage is old": round 2 M3), words pointing to parts by
     a photo, side or area as old or fine ("photo 3 damage is old", "the
     left side is old": trial prep M3; not an "ok" / "good morning"
     opening or closing a message, nor "rear bumper": review of #126 L1;
     but "cermin depan ok", "front glass old", a name the naming rules
     don't know: second review of #126)
     and a part named by another
     name ("the tailgate", "the hood", "the headlight", "lampu depan kiri":
     round 1 M2; "cermin sisi", "spion": trial prep M3; not "cermin
     depan", the windscreen: review of #126 L1) leave the re-read's
     list; "not damaged" removals, the
     Yes/No questions, their taps and Undo; a side swapped by words; a
     reporter's level;
 30. all four switches off (the default): build_draft as before -- the
     plate as the AI's value leaves it, the story byte for byte as the AI
     wrote it, the re-read's list -- and none of F4-F6's code runs; each
     switch joins the detection profile only once on. M4 off: a plate read
     that differs from the typed one asks nothing, the draft and the filed
     case carry no plate check, a "pl:" tap does nothing, a typed "yes"
     files at once, and none of M4's code runs.

Found on the staging bot (2026-12-19):

 31. the car's make and model the first read gave stay when a side
     correction's re-read leaves the model out ("wrong side ... it's the
     RIGHT side" showed "Honda (SUV)"): in the draft, the chat's car line
     and what is filed (flow._carry_over_vehicle); words about the car
     ("the model is wrong", "this isn't my car") or a car-type tap put
     nothing back: the re-read's answer stands (PR #127 review M1, M2).

Owner decision M4 (20 Dec 2026), and the review of #128 (round 1):

 32. (M4) TELEGRAM_PLATE_CHECK on (default off): the plate the reporter
     gave against the plates the AI read for the car (flow.check_plate).
     The same plate -- spacing, case, a hyphen aside, O as 0 and I as 1 --
     nothing. Different: one neutral question after the summary -- "The
     number plate in your photos looks different from the one you gave
     (TST 4321). Is TST 4321 right?" [✅ Yes, it's right] [Fix the plate],
     buttons a short token and the answer, the plate read never shown --
     and the draft carries a plate check, filed with the case and printed
     as one line under the registration number in the PDF ("Plate check:
     ... Please verify.", never the plate read). Asked once per plate
     given: later redrafts ask nothing, a new misread neither (and a Yes
     stands, review M3); a new plate given asks again, with a new token.
     Yes, tapped: "Noted: <the plate asked about>", the PDF line adds
     "(reporter confirmed the plate given)", no AI call; typed ("yes",
     "betul", "ok.") while the question is open: the same, never a
     Confirm (review M1); a second tap "Already answered."; a tap on an
     older question, on a plate since changed, after the save or forged:
     "That question is out of date", nothing changed. Fix the plate:
     "Please type the correct number plate ...", then a message with one
     plate in it ("wxy1234", "should be TST 9999", "plat betul TST 9999",
     "tst-9999", "Vehicle Plate: TST 9999") is the typed plate, set on the
     draft at once (a failed redraft still files it, review L1), and counts
     as confirmed -- no second question about it, the PDF line confirmed
     if the photos still differ, none if they now match (trial 20 Dec
     2026; a later caption's plate is still asked about) -- so does a
     photo's "Vehicle Plate:" caption sent then (review of #129 L3), never
     the third party's plate, and a failed redraft after it still files it
     (round 2 L2); a message
     without one: "Please send just the plate" once, then words as before
     (review M2). Which reads count: not the plate the AI was told, given
     back; not one a draft took from the reporter's words; every other --
     so the true plate then another is asked about, a fixed typo is not.
     The third party's plate read as the car's: the same neutral question.
     F5 on or off: one line in the PDF (the story isn't printed there).
     Never blocks Confirm & save.
 33. (small batch 11, R5-L1) words that ask about more parts than the 3
     questions hold -- more than 3 said out, or take-off questions that
     leave no room for a part a tap took off that the words put back --
     get the same 3 questions as before, then one plain note: "I can only
     ask about 3 parts at a time. Send the rest again after these." No
     note when everything was asked (3 or fewer), nor on the next redraft
     that asks about fewer; a note that can't be sent changes nothing.

Known and decided, left as they are:
  * second review L4: a part a new photo shows that the read gives no photo
    for is not added (_carry_over_damage);
  * second review L6: the template sent as one photo's caption and an
    ordinary caption on a later photo make the ordinary one a correction,
    so the AI's reading of the typed details it is about (field by field
    since F1, section 24) wins from the first draft (telegram._handle_photo);
  * third review L3: before the first draft, a second labelled message (a
    typed "What happened:", another labelled caption) re-pins every typed
    field, so a caption's correction between them is lost (master is
    worse: the photo's reading wins);
  * third review L6: when parts are added from new photos the overall
    severity rises to the most severe part on the list, an old one's too;
  * third review L7 (later list): Malay-only damage words ("bonet tak
    rosak", "pintu kemek") are not taken as words about the damage, so the
    list is kept as a time correction's is (as master); changing it changes
    which AI output is used;
  * round 4 (later list, behind the accuracy gate: it changes the AI's
    input): the prompt doesn't say the reporter's messages are in the order
    sent, so an older "the plate is actually ..." above a caption's
    "Vehicle Plate:" line could still read as the correction;
  * F1: only a plate the reporter typed replaces a typed plate -- "the
    plate is wrong, see the photo" keeps the typed one until they type it;
  * F2: a part the re-read KEPT is asked about only on firm words
    (flow._firmly_out, which splits on "and"/"dan", so "the bonnet is not
    damaged and the left door is dented" asks about a kept bonnet); a part
    the re-read DROPPED is recorded as taken out on _said_out's looser
    reading, as before -- so with that same sentence a dropped bonnet is
    only "gone", not "taken out" (round 5 L1, same as master). WhatsApp
    has no buttons: a part its re-read keeps stays (as master; its own
    test, case 4);
  * round 2 L4: short names ("the boot", "the sensor") and "the damage is
    old" ask nothing -- master's rule (the AI decides) applies ("the rear
    bumper and boot lid are not damaged" asks about both since round 3
    L3);
  * round 3 L4: "it was the third party" and "not my fault, third party"
    count only as a clause that is the kind alone (to a ".,;!?" or the
    end), so "it was the third party that hit us" and "a third party
    lorry" keep the typed type of claim;
  * round 2 L5: on the full-detection path (switch off), a pinned plate can
    outlive a failed save of the website draft.
  * F4: a plate shape the code doesn't know ("WXY1234A" run together, a
    special plate) is left to the AI, as before; in one redraft (an
    earlier one failed), a newer message naming a plate that isn't a
    correction or is about another vehicle leaves the plate as before, so
    an older "plate salah, TST 9999" in the same redraft waits for the AI;
    a message F4 doesn't take ("check plate WXY 5678") is the AI's, as on
    master: a read that takes WXY 5678 from it as the car's still replaces
    the typed plate, unless the message is about another vehicle;
  * F5: a known plate not named as the insured car's ("Kereta ABC 1234
    ...", "The vehicle ABC 1234 ...") stays as written; a sentence setting
    plates against each other that holds a fact of the accident stays as
    written, never rewritten; a VIN-only or plate-only story is left as
    written rather than emptied. Only build_draft's story (Telegram and
    WhatsApp chats): the website's reading is not touched;
  * F6: in doubt -- "only", "the rest", "other", a part's other name --
    the re-read's list stands rather than a part coming back unasked; it
    never asks (round 2 M3 kept to the goal: nothing disappears unasked);
  * F4-F6: the switches work in build_draft, which WhatsApp shares
    (WhatsApp is not deployed): on, each applies to both chats.

Offline: fake Telegram updates and downloads, no AI call, a temporary
database and storage folder. Made-up people and plates only.

    python scripts/test_telegram_redraft_photos.py
"""
import asyncio
import logging
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fake_secrets import fake_telegram_token

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="telegram-redraft-photos-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake-company-key"
os.environ["TELEGRAM_BOT_TOKEN"] = fake_telegram_token("123456789", "fake-token-for-redraft-tests-abcdefgh")
os.environ["PUBLIC_BASE_URL"] = "https://carlink.test/"
os.environ["MIN_FREE_DISK_GB"] = "0"
for _var in ("GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_PDF_IN_CHAT", "TELEGRAM_FULL_DETECTION", "CARLINK_STACK",
             "TELEGRAM_KEEP_UNNAMED_PARTS", "TELEGRAM_PLATE_FROM_WORDS", "TELEGRAM_STORY_CLEAN",
             "TELEGRAM_PLATE_CHECK"):
    os.environ.pop(_var, None)

from PIL import Image  # noqa: E402

import app.channels.telegram as tg  # noqa: E402
import app.conversation.flow as flow  # noqa: E402
from app.auth.core import utc_now  # noqa: E402
from app.conversation import state  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import ChatLink, Report, User  # noqa: E402
from app.reports.schema import DamageSummaryItem, SecurityIncidentDraft, ThirdPartyInfo, VehicleInfo  # noqa: E402
from app.reports.taxonomy import CANONICAL_SEVERITIES  # noqa: E402

CHAT = 6702
_photo = Path(_tmp, "sample.jpg")
Image.new("RGB", (64, 48), (200, 60, 30)).save(_photo, "JPEG")
FAILS: list = []

TEMPLATE_REPLY = (
    "Vehicle Plate: TST 4321\n"
    "Requested by (insurer / company): Test Requester Co\n"
    "Type of claim (Own damage / Third party): Own damage\n"
    "Workshop: Test Workshop\n"
    "Date/time of accident: 2026-12-01 08:00\n"
    "Damaged Side (Left / Right / Front / Rear): Front\n"
    "What happened: Hit a pole while parking"
)
TIME_FIX = "correction: the time was 16:45 not 08:00"
NO_BONNET = "the bonnet is not damaged"
MIRROR = "also the left wing mirror is broken"
BONNET_BACK = "also the bonnet is scratched after all"


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


# --- the fake Gemini -------------------------------------------------------------

# Photo number (1-based, its place in the case) -> the damaged part it shows.
# Photos 1-3 are the first draft's; 4 and up are the ones added in review.
SHOWS = {1: "Front Bumper", 2: "Bonnet", 3: "Front Bumper", 4: "Left Front Door", 5: "Left Front Door",
         6: "Left Front Door"}
SEVERITY = {"Front Bumper": "Moderate", "Bonnet": "Minor", "Left Front Door": "Severe", "Left Wing Mirror": "Minor"}
NAMED = tuple(SEVERITY)
AI = {"stubborn": False, "fail": 0, "drop": None, "facts": False, "shows": None, "sev": {}, "level": None,
      "plate": None, "when": None, "where": None, "names": None, "deaf_plate": False, "story": None, "third": None,
      "car": None}
FRESH_AI = dict(AI)
# What the AI "reads off the photos" when AI["facts"] (made up): each loses to
# the typed template's value.
PHOTO_FACTS = {"plate": "AIR 0001", "when": "2026-11-30 10:00", "claim": "Third party", "workshop": "Sign Shop Garage",
               "requested_by": "Logo On The Van"}
# Per AI call: (photos it was sent, the known facts it was given, the words,
# the known facts exactly as given: None when none).
READS: list = []
OTHER = "Other: "  # in AI["shows"], "Other: rear air vent" is an unlisted part with that name


def fake_gemini(description, photo_paths, known_facts=None, **_kw):
    """draft_report without AI: the parts its photos show (SHOWS), then the
    reporter's words -- a line saying a part "is not damaged" takes it
    out, one starting "also" adds the parts it names -- unless AI["stubborn"]:
    a re-read that goes by the photos alone and ignores the words, as the
    model's fresh re-reads have done (the reason _carry_over_damage exists).
    AI["drop"]: a part this read leaves out, photos or not (a noisy re-read).
    AI["shows"]: photo number -> the parts it shows, for this read (in place of
    SHOWS; "Other: <name>" an unlisted part); AI["sev"]: a part's severity
    ("-": the read leaves it unrated);
    AI["level"]: the read's overall label, whatever its parts say.
    The time: 16:45 once a message says so (2026-12-02 08:00 once one says
    that). AI["facts"]: the plate, date, type of claim, workshop and
    requester it reads off the photos (PHOTO_FACTS) -- the plate from the
    words' last "the plate is actually ..." or "Vehicle Plate: ..." when
    they say so, the type of claim from their last "it was own damage" /
    "it was third party" / "make it ..." / "change to ..." or a line that is
    only the kind. AI["plate"], AI["when"], AI["where"]: the plate, date/time
    and location
    this read gives whatever the words say (a read that forgets them).
    AI["names"]: more part names in damaged_parts than its damage list has
    (a read whose two lists disagree). AI["deaf_plate"] (F4): a read that
    never picks the plate out of the words -- it gives the plate it was told
    as a known fact (the typed one: what the model did on staging), or the
    photo's on a first read. AI["story"] (F5): the story ("What happened")
    it writes; AI["third"]: a third party's plate it reads. AI["car"]: the
    make, model, body type... it reads off the photos (made up; a key left
    out is left empty, as the model leaves a model it can't read)."""
    READS.append((len(photo_paths), dict(known_facts or {}), description, known_facts))
    if AI["fail"]:
        AI["fail"] -= 1
        raise RuntimeError("fake AI unavailable")
    found: dict[str, str | None] = {}
    shows = AI["shows"] or {n: [part] for n, part in SHOWS.items()}
    for n in range(1, len(photo_paths) + 1):
        for part in shows.get(n, []):
            found.setdefault(part, f"P{n:02d}")
    known = set(NAMED) | {part for parts in shows.values() for part in parts}
    if not AI["stubborn"]:
        for line in description.splitlines():
            low = line.lower()
            named = [p for p in known if p.lower() in low]
            if "not damaged" in low:
                for p in named:
                    found.pop(p, None)
            elif low.startswith("also"):
                for p in named:
                    found.setdefault(p, None)
    if AI["drop"]:
        found.pop(AI["drop"], None)
    items = [DamageSummaryItem(part="Other / Not Listed" if p.startswith(OTHER) else p,
                               other_part_name=p[len(OTHER):] if p.startswith(OTHER) else None,
                               damage_type="Dent", severity=None if AI["sev"].get(p) == "-"
                               else AI["sev"].get(p) or SEVERITY.get(p, "Moderate"),
                               photo_reference=ref, ai_confidence="High" if ref else None)
             for p, ref in found.items()]
    worst = max((CANONICAL_SEVERITIES.index(i.severity) for i in items if i.severity), default=None)
    if AI["level"]:
        worst = CANONICAL_SEVERITIES.index(AI["level"])
    facts = {}
    if AI["facts"]:
        said = re.findall(r"(?:plate is (?:actually )?|Vehicle Plate:\s*)([A-Z]{3} ?\d{4})", description)
        claim = re.findall(r"(?:it was |make it |change to |^)(own damage|third party)\b", description,
                           re.IGNORECASE | re.MULTILINE)
        facts = dict(
            vehicle_info={"plate_number": (known_facts or {}).get("vehicle plate") or PHOTO_FACTS["plate"]
                          if AI["deaf_plate"] else AI["plate"] or (said[-1] if said else PHOTO_FACTS["plate"])},
            insurance_details={"claim_type": claim[-1].capitalize() if claim else PHOTO_FACTS["claim"],
                               "workshop_assigned": PHOTO_FACTS["workshop"]},
            cover_page={"requested_by": PHOTO_FACTS["requested_by"]},
        )
    when = AI["when"] or ("2026-12-02 08:00" if "2026-12-02 08:00" in description
                          else "2026-12-01 16:45" if "16:45" in description
                          else PHOTO_FACTS["when"] if AI["facts"] else None)
    if AI["third"]:
        facts["third_party_info"] = {"plate_number": AI["third"]}
    if AI["car"]:
        facts["vehicle_info"] = {**(facts.get("vehicle_info") or {}), **AI["car"]}
    return SecurityIncidentDraft(
        description=AI["story"] or "(fake read)", damage_summary=items,
        damaged_parts=[i.part for i in items] + [p for p in AI["names"] or [] if p not in {i.part for i in items}],
        severity_level=CANONICAL_SEVERITIES[worst] if worst is not None else None,
        incident_datetime=when, location=AI["where"], **facts,
    )


# --- fake Telegram ----------------------------------------------------------------

class Outbox:
    def __init__(self):
        self.sent: list[str] = []
        # (text, reply_markup) per message sent, in order.
        self.markups: list = []
        # (text, reply_markup) per message edited in place (a question
        # answered), and the taps' quick answers (toasts), in order.
        self.edits: list = []
        self.toasts: list = []
        # A message starting so fails to send (a question that can't go).
        self.fail_prefix: str | None = None
        # Each message sent's id, in order; the summaries edited in place by
        # id (message_id, text, reply_markup); True: such an edit fails.
        self.ids: list[int] = []
        self.summary_edits: list = []
        self.fail_summary_edit = False


class FakeFile:
    async def download_to_drive(self, path):
        Path(path).write_bytes(_photo.read_bytes())


class FakePhoto:
    async def get_file(self):
        return FakeFile()


class FakeMessage:
    def __init__(self, outbox: Outbox, text=None, photo=False, media_group_id=None, caption=None):
        self.outbox = outbox
        self.text = text
        self.caption = caption
        self.photo = [FakePhoto()] if photo else []
        self.document = None
        self.media_group_id = media_group_id
        self.forward_origin = None

    async def reply_text(self, text, **kw):
        await asyncio.sleep(0)
        if self.outbox.fail_prefix and text.startswith(self.outbox.fail_prefix):
            raise RuntimeError("fake Telegram: not sent")
        self.outbox.sent.append(text)
        self.outbox.markups.append((text, kw.get("reply_markup")))
        self.outbox.ids.append(1000 + len(self.outbox.ids))
        return SimpleNamespace(message_id=self.outbox.ids[-1], chat_id=CHAT)

    def get_bot(self):
        return FakeBot(self.outbox)


def message_update(outbox: Outbox, **message_kw):
    msg = FakeMessage(outbox, **message_kw)
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=CHAT, username=f"tg{CHAT}", full_name="Test Phone", first_name="Test"),
        effective_chat=SimpleNamespace(id=CHAT, type="private"),
        effective_message=msg, message=msg, callback_query=None,
    )


async def photo(out: Outbox, album: str | None = None, caption: str | None = None) -> None:
    await tg.handle_photo(message_update(out, photo=True, media_group_id=album, caption=caption), None)


async def text(out: Outbox, words: str) -> None:
    await tg.handle_text(message_update(out, text=words), None)


class FakeBot:
    def __init__(self, outbox: Outbox):
        self.outbox = outbox

    async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None, **_kw):
        await asyncio.sleep(0)
        if self.outbox.fail_summary_edit or chat_id != CHAT:
            raise RuntimeError("fake Telegram: not edited")
        self.outbox.summary_edits.append((message_id, text, reply_markup))


class FakeQuery:
    def __init__(self, data: str, message: FakeMessage):
        self.data = data
        self.message = message

    def get_bot(self):
        return FakeBot(self.message.outbox)

    async def answer(self, text=None, **_kw):
        await asyncio.sleep(0)
        if text:
            self.message.outbox.toasts.append(text)

    async def edit_message_text(self, text, reply_markup=None, **_kw):
        await asyncio.sleep(0)
        self.message.outbox.edits.append((text, reply_markup))


async def tap(out: Outbox, data: str) -> None:
    """A button on the draft (a side, an insurer), as the chat lock takes it."""
    query = FakeQuery(data, FakeMessage(out))
    await tg.handle_callback(SimpleNamespace(
        effective_user=SimpleNamespace(id=CHAT, username=f"tg{CHAT}", full_name="Test Phone", first_name="Test"),
        effective_chat=SimpleNamespace(id=CHAT, type="private"),
        effective_message=query.message, message=None, callback_query=query,
    ), None)


def session():
    return state.find_session(str(CHAT))


class AlbumClock:
    """The album's wait (telegram._album_wait) in the test's hands: no wait
    is over until release()."""

    def __init__(self):
        self.go = asyncio.Event()
        self.patch = mock.patch.object(tg, "_album_wait", self._wait)

    async def _wait(self):
        await self.go.wait()

    def __enter__(self):
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()

    async def release(self) -> None:
        """The wait is over: the album's one timer runs its redraft, and
        this returns once it is done."""
        task = session().album_ack
        self.go.set()
        if task is not None:
            await task
        for _ in range(10):
            await asyncio.sleep(0)


async def album(out: Outbox, count: int, name: str, caption: str | None = None, before_wait=None) -> None:
    """`count` photos as one album; `before_wait` (a send) before its wait
    is over."""
    with AlbumClock() as clock:
        for i in range(count):
            await photo(out, album=name, caption=caption if i == 0 else None)
        if before_wait is not None:
            await before_wait(out)
        await clock.release()


async def first_draft(photos: int = 3, template: str = TEMPLATE_REPLY, **ai) -> Outbox:
    """A new chat: photos 1..photos on their own, the template, its draft
    (ai: this case's AI settings)."""
    state.reset_session(str(CHAT))
    AI.update(FRESH_AI, sev={})
    AI.update(ai)
    READS.clear()
    out = Outbox()
    for _ in range(photos):
        await photo(out)
    await text(out, template)
    return out


def parts() -> list[str]:
    return [i.part for i in (session().draft.damage_summary or [])]


def fake_render_pdf(data, photo_paths, output_path, report_id=None, unverified=None, slot_wait=None):
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4 fake report\n%%EOF\n")


# The HTML of each PDF html_render_pdf made, in order.
PDF_HTML: list = []


def html_render_pdf(data, photo_paths, output_path, report_id=None, unverified=None, slot_wait=None):
    """tg.render_pdf as it is (renderer.render_pdf: the real template and
    report_view), only Chromium's part replaced: the HTML kept in PDF_HTML,
    a fake PDF file written. No photos (the appendix is not what is checked)."""
    from app.rendering import renderer

    def keep(html, path, slot_wait=None):
        PDF_HTML.append(html)
        fake_render_pdf(data, [], path)

    with mock.patch.object(renderer, "html_to_pdf", keep):
        renderer.render_pdf(data, [], output_path, report_id=report_id, unverified=unverified, slot_wait=slot_wait)


def last_filed() -> dict | None:
    db = SessionLocal()
    try:
        report = db.query(Report).order_by(Report.created_at.desc()).first()
        return report.data if report else None
    finally:
        db.close()


def filed_count() -> int:
    """How many cases are filed so far."""
    db = SessionLocal()
    try:
        return db.query(Report).count()
    finally:
        db.close()


def last_summary(out: Outbox) -> str:
    return next((t for t in reversed(out.sent) if t.startswith("👤 Filing as")), "")


def summary_id(out: Outbox) -> int | None:
    """The id of the last summary sent."""
    return next((out.ids[i] for i in range(len(out.sent) - 1, -1, -1) if out.sent[i].startswith("👤 Filing as")), None)


def shown_summary(out: Outbox) -> str:
    """The last summary sent, as the chat shows it now: edited in place."""
    edited = [said for at, said, _ in out.summary_edits if at == summary_id(out)]
    return edited[-1] if edited else last_summary(out)


def summary_buttons(out: Outbox) -> list[str]:
    """The last in-place summary edit's button data."""
    markup = out.summary_edits[-1][2] if out.summary_edits else None
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


def edits(out: Outbox, since: int = 0) -> list[tuple[str, list[str], list[str]]]:
    """The questions edited in place after the first `since` edits: (text,
    button labels, button data)."""
    return [(said, [b.text for row in markup.inline_keyboard for b in row] if markup else [],
             [b.callback_data for row in markup.inline_keyboard for b in row] if markup else [])
            for said, markup in out.edits[since:]]


def questions(out: Outbox, since: int = 0, ask: str = "Take ") -> list[tuple[str, list[str], list[str]]]:
    """The "Take ... off the list?" questions (ask "Put ": "Put ... back on
    the list?") sent after the first `since` messages: (text, button labels,
    button data)."""
    return [(said, [b.text for row in markup.inline_keyboard for b in row],
             [b.callback_data for row in markup.inline_keyboard for b in row])
            for said, markup in out.markups[since:] if said.startswith(ask) and markup is not None]


def returns(out: Outbox, since: int = 0) -> list[tuple[str, list[str], list[str]]]:
    return questions(out, since, ask="Put ")


# --- the checks -------------------------------------------------------------------

async def check_correction_then_photos() -> None:
    print("1. a correction, then an album showing a new damaged part")
    out = await first_draft()
    check(parts() == ["Front Bumper", "Bonnet"] and session().draft.incident_datetime == "2026-12-01 08:00",
          "first draft: the 2 parts photos 1-3 show, the template's time", (parts(), session().draft.incident_datetime))
    check(READS[0][2] == "Hit a pole while parking", "...its AI given what happened, nothing else (no captions)",
          READS[0][2])
    await text(out, TIME_FIX)
    check(parts() == ["Front Bumper", "Bonnet"] and session().draft.incident_datetime == "2026-12-01 16:45",
          "the correction: same parts, the time corrected", (parts(), session().draft.incident_datetime))
    await album(out, 2, "a1")
    check(READS[-1][0] == 5, "ONE redraft, with all 5 photos", READS)
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "the album's redraft lists the door photos 4-5 show, and keeps the earlier parts", parts())
    door = next((i for i in session().draft.damage_summary if i.part == "Left Front Door"), None)
    check(door is not None and door.photo_reference == "P04" and door.severity == "Severe",
          "...with what the read said about it (photo, severity)", door)
    check(session().draft.incident_datetime == "2026-12-01 16:45", "...and the corrected time stays",
          session().draft.incident_datetime)
    check(session().draft.severity_level == "Severe", "...and the overall severity rises with the new part",
          session().draft.severity_level)
    check(session().draft.damaged_parts == ["Front Bumper", "Bonnet", "Left Front Door"],
          "...damaged_parts too", session().draft.damaged_parts)
    check("Left Front Door" in last_summary(out), "the chat's draft names the door", last_summary(out))
    check("Front Bumper" in READS[-1][1].get("damage already identified from the photos", ""),
          "the AI was told the damage already found", READS[-1][1])

    print("2. the same with one photo on its own, and with the correction sent during the album's wait")
    out = await first_draft()
    await text(out, TIME_FIX)
    await photo(out)
    check(READS[-1][0] == 4 and parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "a photo on its own: its redraft lists the door", (READS[-1][0], parts()))

    out = await first_draft()
    await album(out, 2, "a2", before_wait=lambda o: text(o, TIME_FIX))
    check(len(READS) == 2 and READS[-1][0] == 5, "a correction during the album's wait: one redraft, all 5 photos",
          [r[0] for r in READS])
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"]
          and session().draft.incident_datetime == "2026-12-01 16:45",
          "...it lists the door and has the corrected time", (parts(), session().draft.incident_datetime))
    await text(out, "it was at the carpark exit")
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "a second correction with no new photos: the list kept as it is", parts())


async def check_plain_album() -> None:
    print("3. an album with no words in between")
    out = await first_draft()
    await album(out, 2, "a3")
    check(READS[-1][0] == 5 and parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "the redraft keeps the earlier parts and lists the door (section 26)", (READS[-1][0], parts()))
    check("Left Front Door" in last_summary(out), "the chat's draft names it", last_summary(out))


async def check_damage_edits_stick() -> None:
    print("4. the reporter's own damage edits stick when a re-read ignores the words")
    out = await first_draft()
    await text(out, NO_BONNET)
    check(parts() == ["Front Bumper"], "'the bonnet is not damaged': the bonnet goes", parts())
    await text(out, TIME_FIX)
    check(parts() == ["Front Bumper"], "a correction: still no bonnet", parts())
    AI["stubborn"] = True
    await album(out, 2, "a4")
    check(parts() == ["Front Bumper", "Left Front Door"],
          "new photos, the re-read listing the bonnet again: the door added, the bonnet stays out", parts())

    out = await first_draft()
    await text(out, NO_BONNET)
    AI["stubborn"] = True
    await album(out, 2, "a5")
    check(parts() == ["Front Bumper", "Left Front Door"],
          "the same with no correction between the edit and the photos", parts())
    await photo(out)
    check(parts() == ["Front Bumper", "Left Front Door"], "...and after one more photo", parts())

    out = await first_draft()
    await text(out, MIRROR)
    check(parts() == ["Front Bumper", "Bonnet", "Left Wing Mirror"], "'also the left wing mirror is broken': added",
          parts())
    AI["stubborn"] = True
    await album(out, 2, "a6")
    check(parts() == ["Front Bumper", "Bonnet", "Left Wing Mirror", "Left Front Door"],
          "new photos (no mirror in any): the mirror kept, the door added", parts())

    out = await first_draft()
    await text(out, NO_BONNET)
    await text(out, BONNET_BACK)
    check(parts() == ["Front Bumper", "Bonnet"], "the bonnet taken out, then put back by words", parts())
    AI["stubborn"] = True
    await album(out, 2, "a7")
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "new photos: the bonnet stays, the door added", parts())

    out = await first_draft()
    AI["stubborn"] = True
    await album(out, 2, "a8", caption="also the left front door is dented")
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"],
          "an album whose caption is about the damage: the re-read's list stands, as before", parts())


async def check_failed_redraft() -> None:
    print("5. a damage edit whose redraft failed, then a correction")
    out = await first_draft()
    AI["fail"] = 1
    await text(out, NO_BONNET)
    check(out.sent[-1] == tg.DRAFT_FAILED and parts() == ["Front Bumper", "Bonnet"],
          "the AI failing: the draft as it was, and it says so", (out.sent[-1], parts()))
    await text(out, TIME_FIX)
    check(parts() == ["Front Bumper"] and session().draft.incident_datetime == "2026-12-01 16:45",
          "the correction's redraft applies the bonnet edit too, and the time", (parts(),
                                                                                 session().draft.incident_datetime))


async def check_correction_keeps_list() -> None:
    print("6. a correction with no new photos, the re-read dropping a part")
    out = await first_draft()
    AI["drop"] = "Bonnet"
    await text(out, TIME_FIX)
    check(parts() == ["Front Bumper", "Bonnet"] and session().draft.severity_level == "Moderate",
          "the list and the severity kept whole, as before", (parts(), session().draft.severity_level))


def typed() -> tuple:
    """The draft's plate, date/time, type of claim, workshop and requester."""
    d = session().draft
    return (d.vehicle_info.plate_number, d.incident_datetime, d.insurance_details.claim_type,
            d.insurance_details.workshop_assigned, d.cover_page.requested_by)


TYPED = ("TST 4321", "2026-12-01 08:00", "Own damage", "Test Workshop", "Test Requester Co")


async def check_typed_details_win() -> None:
    print("7. the typed details win over what the AI reads off the photos")
    for how, caption in (("an album captioned before the template", "front damage, close-ups follow"),
                         ("no caption first (unchanged)", None)):
        state.reset_session(str(CHAT))
        AI.update(FRESH_AI, sev={}, facts=True)
        out = Outbox()
        await album(out, 3, f"t-{bool(caption)}", caption=caption)
        check(session().pending_edits == ([caption] if caption else []), f"{how}: the caption is kept as words",
              session().pending_edits)
        await text(out, TEMPLATE_REPLY)
        check(typed() == TYPED, f"{how}: the first draft has the typed details, not the AI's photo reading", typed())
        await album(out, 2, f"t2-{bool(caption)}")
        check(typed() == TYPED and len(parts()) == 3, f"{how}: an album later (no words): still the typed details",
              (typed(), parts()))
        await text(out, "the plate is actually TST 9999")
        # Only the plate changes: the words are about it, not the others
        # (build_draft's rule for corrections, field by field: section 24).
        check(typed() == ("TST 9999", *TYPED[1:]), f"{how}: a plate correction typed after the template wins",
              typed())
        await photo(out, caption="Vehicle Plate: TST 5555")
        check(typed()[0] == "TST 5555", f"{how}: the template's plate sent again as a caption in review wins",
              typed())
        check(caption is None or caption in session().pending_edits[:1], f"{how}: the caption's words kept", caption)


LEFT_TEMPLATE = TEMPLATE_REPLY.replace("Rear): Front", "Rear): Left")
RIGHT_TEMPLATE = TEMPLATE_REPLY.replace("Rear): Front", "Rear): Right")


def others() -> list:
    return [i.other_part_name.lower() for i in session().draft.damage_summary if i.part == "Other / Not Listed"]


async def check_new_photo_parts() -> None:
    print("8. photos added: only what the NEW photos show, no second name for a listed part")
    first = {1: ["Headlamp (side undetermined)"], 2: ["Front Bumper"], 3: ["Bonnet"]}
    for how, album_read, want in (
        ("the new photo places it", {2: ["Front Bumper"], 3: ["Bonnet"], 4: ["Left Headlamp", "Left Front Fender"]},
         ["Left Headlamp", "Front Bumper", "Bonnet", "Left Front Fender"]),
        ("only an old photo places it", {1: ["Left Headlamp"], 2: ["Front Bumper"], 3: ["Bonnet"],
                                         4: ["Left Front Fender"]},
         ["Headlamp (side undetermined)", "Front Bumper", "Bonnet", "Left Front Fender"]),
    ):
        out = await first_draft(shows=first)
        await text(out, TIME_FIX)
        AI["shows"] = album_read
        await album(out, 1, f"h1a-{how[:8]}")
        check(parts() == want, f"a '(side undetermined)' headlamp, {how}: {want}", parts())
    out = await first_draft(template=RIGHT_TEMPLATE, shows=first)
    await text(out, TIME_FIX)
    AI["shows"] = {2: ["Front Bumper"], 3: ["Bonnet"], 4: ["Left Headlamp"]}
    await album(out, 1, "h1a-right")
    check(parts() == ["Headlamp (side undetermined)", "Front Bumper", "Bonnet"],
          "...the reporter said Right, the new photo says Left: not placed, not added", parts())
    upgraded = None
    out = await first_draft(shows=first)
    await text(out, TIME_FIX)
    AI["shows"] = {2: ["Front Bumper"], 3: ["Bonnet"], 4: ["Left Headlamp"]}
    await album(out, 1, "h1a-meta")
    upgraded = session().draft.damage_summary[0]
    check(upgraded.part == "Left Headlamp" and upgraded.photo_reference == "P01"
          and session().draft.damaged_parts[0] == "Left Headlamp",
          "...placed in place, keeping its own photo; damaged_parts renamed too",
          (upgraded.part, upgraded.photo_reference, session().draft.damaged_parts))

    for how, album_read in (("an old photo", {1: ["Right Front Door"], 2: ["Front Bumper"], 3: ["Left Wing Mirror"]}),
                            ("the new photo", {2: ["Front Bumper"], 3: ["Right Front Door", "Left Wing Mirror"]})):
        out = await first_draft(photos=2, template=LEFT_TEMPLATE, shows={1: ["Left Front Door"], 2: ["Front Bumper"]})
        await text(out, TIME_FIX)
        AI["shows"] = album_read
        await album(out, 1, f"h1b-{how[:5]}")
        check(parts() == ["Left Front Door", "Front Bumper", "Left Wing Mirror"],
              f"the reporter said Left; the re-read calls the door 'Right' in {how}: no second door", parts())

    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Other: rear air vent"]})
    await text(out, TIME_FIX)
    AI["shows"] = {1: ["Front Bumper"], 3: ["Other: rear bumper air vent", "Other: rear wiper arm"]}
    await album(out, 1, "h1c")
    check(others() == ["rear air vent", "rear wiper arm"],
          "an unlisted part renamed in the new photo is the same part; a different one is added", others())


async def check_added_severity() -> None:
    print("9. the overall severity rises only to the parts added")
    out = await first_draft(photos=1, shows={1: ["Front Bumper"]})
    await text(out, TIME_FIX)
    AI.update(shows={1: ["Front Bumper"], 2: ["Left Wing Mirror"]}, level="Severe")
    await album(out, 1, "m1a")
    check(parts() == ["Front Bumper", "Left Wing Mirror"] and session().draft.severity_level == "Moderate",
          "a Minor part added, the read's overall label Severe: still Moderate", (parts(),
                                                                                  session().draft.severity_level))
    out = await first_draft(photos=1, shows={1: ["Bonnet"]})
    await text(out, TIME_FIX)
    AI.update(shows={1: ["Bonnet"], 2: ["Left Front Fender"]}, sev={"Left Front Fender": "Moderate"}, level="Severe")
    await album(out, 1, "m1b")
    check(session().draft.severity_level == "Moderate",
          "a Moderate part added over Minor, the read saying Severe: Moderate, never past it",
          session().draft.severity_level)
    out = await first_draft(photos=1, shows={1: ["Front Bumper"]})
    AI["level"] = "Minor"
    await text(out, "severity should be minor")
    check(session().draft.severity_level == "Minor", "'severity should be minor': Minor",
          session().draft.severity_level)
    await text(out, TIME_FIX)
    AI.update(shows={1: ["Front Bumper"], 2: ["Left Front Door"]}, level="Severe")
    await album(out, 1, "m1c")
    check(parts() == ["Front Bumper", "Left Front Door"] and session().draft.severity_level == "Severe",
          "...a Severe part added later: lifted to Severe, never below a part (second review L2)",
          (parts(), session().draft.severity_level))


async def check_removals_stick() -> None:
    print("10. a part the reporter's words removed stays removed")
    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
    await text(out, NO_BONNET)
    AI["stubborn"] = True
    await tap(out, "side_left")
    check(parts() == ["Front Bumper"], "'the bonnet is not damaged', then a side tap re-read listing it: still out",
          parts())
    AI["shows"] = {1: ["Front Bumper"], 2: ["Bonnet"], 3: ["Left Front Door"]}
    await album(out, 1, "m2a")
    check(parts() == ["Front Bumper", "Left Front Door"], "...and after new photos", parts())
    AI["stubborn"] = False
    await text(out, BONNET_BACK)
    check("Bonnet" in parts(), "'also the bonnet is scratched after all': back", parts())

    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
    await text(out, "the front bumper and bonnet are not damaged")
    check(parts() == [], "every part removed by words", parts())
    AI.update(stubborn=True, shows={1: ["Front Bumper"], 2: ["Bonnet"], 3: ["Left Front Door"]})
    await album(out, 1, "m2z")
    check(parts() == ["Left Front Door"], "...then photos: only the new photo's part, not the removed ones", parts())

    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
    AI["drop"] = "Bonnet"
    await text(out, "the front bumper is dented, not scratched")
    check(parts() == ["Front Bumper"] and not session().damage_taken_out,
          "the model dropping the bonnet on its own (words about the bumper): not a removal",
          (parts(), session().damage_taken_out))
    AI.update(drop=None, shows={1: ["Front Bumper"], 3: ["Bonnet"]})
    await text(out, TIME_FIX)
    await album(out, 1, "m2n")
    check("Bonnet" in parts(), "...so a new photo of it brings it back", parts())


async def check_caption_order() -> None:
    print("11. captions before the first draft: before the details or after them")
    for how, captions, want in (
        ("a caption, then the template as a caption", ["front damage, close-ups follow", TEMPLATE_REPLY], "TST 4321"),
        ("the template as a caption, then 'sorry plate is TST 9999'", [TEMPLATE_REPLY, "sorry plate is TST 9999"],
         "TST 9999"),
    ):
        state.reset_session(str(CHAT))
        AI.update(FRESH_AI, sev={}, facts=True)
        READS.clear()
        out = Outbox()
        for caption in captions:
            await photo(out, caption=caption)
        await text(out, "Hit a pole while parking")
        check(session().draft.vehicle_info.plate_number == want, f"{how}: the first draft's plate is {want}",
              session().draft.vehicle_info.plate_number)
        words = next(c for c in captions if c != TEMPLATE_REPLY)
        check(len(READS) == 1 and words in READS[0][2], f"{how}: the first draft's AI is given the caption's words",
              READS)
    state.reset_session(str(CHAT))
    AI.update(FRESH_AI, sev={}, facts=True)
    out = Outbox()
    await photo(out, caption="front damage, close-ups follow")
    await text(out, TEMPLATE_REPLY)
    check(session().draft.vehicle_info.plate_number == "TST 4321",
          "a caption, then the template typed: the typed plate (as section 7)", session().draft.vehicle_info.plate_number)


async def check_caption_keeps_story() -> None:
    print("12. a template line as a caption in review keeps what happened")
    out = await first_draft()
    await photo(out, caption="Vehicle Plate: TST 5555")
    check(session().description == "Hit a pole while parking" and "Hit a pole while parking" in READS[-1][2],
          "the story typed before is kept, and the redraft's AI has it", (session().description, READS[-1][2]))
    check(session().draft.vehicle_info.plate_number == "TST 5555", "the caption's plate is applied",
          session().draft.vehicle_info.plate_number)
    await photo(out, caption="What happened: Reversed into a bollard")
    check(session().description == "Reversed into a bollard", "a caption with its own 'What happened:' replaces it",
          session().description)


NO_SIDE_TEMPLATE = TEMPLATE_REPLY.replace("Rear): Front", "Rear): ")
REAR_TEMPLATE = TEMPLATE_REPLY.replace("Rear): Front", "Rear): Rear")


async def check_caption_pins_its_fields() -> None:
    print("13. a template caption in review pins only the fields it carries")
    for caption, what, want in (
        ("Workshop: Test Body Shop", lambda: session().draft.insurance_details.workshop_assigned, "Test Body Shop"),
        ("What happened: Reversed into a bollard", lambda: session().description, "Reversed into a bollard"),
        ("Location: Test Carpark Level 2", lambda: session().draft.location, "Test Carpark Level 2"),
    ):
        out = await first_draft(facts=True)
        await text(out, TIME_FIX)
        await text(out, "the plate is actually TST 9999")
        await photo(out, caption=caption)
        fixed = (session().draft.vehicle_info.plate_number, session().draft.incident_datetime)
        check(fixed == ("TST 9999", "2026-12-01 16:45"),
              f"{caption!r} in review: the plate and time corrected by words before it stay", fixed)
        check(what() == want, "...and the caption's own field is applied", what())
        await text(out, "confirm")
        data = last_filed() or {}
        filed = ((data.get("vehicle_info") or {}).get("plate_number"), data.get("incident_datetime"))
        check(filed == ("TST 9999", "2026-12-01 16:45"), "...and they are what is filed", filed)
    out = await first_draft(facts=True)
    await text(out, "the plate is actually TST 9999")
    await photo(out, caption="Vehicle Plate: TST 5555")
    check(session().draft.vehicle_info.plate_number == "TST 5555", "a plate caption in review: its plate wins",
          session().draft.vehicle_info.plate_number)
    await text(out, "the plate is actually TST 7777")
    check(session().draft.vehicle_info.plate_number == "TST 7777",
          "...and a correction by words after it wins over it", session().draft.vehicle_info.plate_number)


async def check_other_side() -> None:
    print("14. the other side of a listed part: added from a new photo unless the reporter said Left or Right")
    out = await first_draft(photos=2, shows={1: ["Left Headlamp"], 2: ["Front Bumper"]})
    await text(out, TIME_FIX)
    AI["shows"] = {1: ["Left Headlamp"], 2: ["Front Bumper"], 3: ["Right Headlamp"]}
    await album(out, 1, "s1")
    check(parts() == ["Left Headlamp", "Front Bumper", "Right Headlamp"],
          "side Front: the right headlamp a new photo shows is added", parts())
    check("Right Headlamp" in last_summary(out), "...and the chat's draft names it", last_summary(out))

    for how, new, template, want in (
        ("side Front, left one first", ["Left Headlamp", "Right Headlamp"], TEMPLATE_REPLY,
         ["Left Headlamp", "Front Bumper", "Right Headlamp"]),
        ("side Front, right one first", ["Right Headlamp", "Left Headlamp"], TEMPLATE_REPLY,
         ["Right Headlamp", "Front Bumper", "Left Headlamp"]),
        ("the reporter said Left, right one first", ["Right Headlamp", "Left Headlamp"], LEFT_TEMPLATE,
         ["Left Headlamp", "Front Bumper"]),
    ):
        out = await first_draft(photos=2, template=template,
                                shows={1: ["Headlamp (side undetermined)"], 2: ["Front Bumper"]})
        await text(out, TIME_FIX)
        AI["shows"] = {1: ["Headlamp (side undetermined)"], 2: ["Front Bumper"], 3: new}
        await album(out, 1, "s2")
        check(parts() == want, f"a '(side undetermined)' headlamp, both sides in the new photo ({how}): {want}",
              parts())

    out = await first_draft(photos=1, template=NO_SIDE_TEMPLATE, shows={1: ["Left Front Door"]})
    await text(out, TIME_FIX)
    AI["shows"] = {1: ["Left Front Door"], 2: ["Right Front Door", "Right Wing Mirror"]}
    await album(out, 1, "s3")
    check(parts() == ["Left Front Door", "Right Front Door", "Right Wing Mirror"],
          "no side stated: the right door and mirror a new photo shows are added", parts())

    out = await first_draft(photos=2, template=REAR_TEMPLATE, shows={1: ["Left Tail Lamp"], 2: ["Rear Bumper"]})
    await text(out, "it was at the carpark exit")
    AI["shows"] = {1: ["Left Tail Lamp"], 2: ["Rear Bumper"], 3: ["Right Tail Lamp"]}
    await photo(out)
    check(parts() == ["Left Tail Lamp", "Rear Bumper", "Right Tail Lamp"],
          "side Rear: one new photo of the right tail lamp: added", parts())

    out = await first_draft(photos=2, shows={1: ["Left Headlamp"], 2: ["Front Bumper"]})
    await text(out, "the left headlamp is not damaged")
    await text(out, "it was at the carpark exit")
    AI["shows"] = {1: ["Left Headlamp"], 2: ["Front Bumper"], 3: ["Right Headlamp"]}
    await album(out, 1, "s4")
    check(parts() == ["Front Bumper", "Right Headlamp"] and session().damage_taken_out == {"Left Headlamp"},
          "the left headlamp taken out, then a new photo of the right one: added, the left still out",
          (parts(), session().damage_taken_out))

    out = await first_draft(photos=2, template=TEMPLATE_REPLY.replace("Rear): Front", "Rear): pintu kiri"),
                            shows={1: ["Left Front Door"], 2: ["Front Bumper"]})
    await text(out, TIME_FIX)
    AI["shows"] = {1: ["Left Front Door"], 2: ["Front Bumper"], 3: ["Right Front Door"]}
    await album(out, 1, "s6")
    check(parts() == ["Left Front Door", "Front Bumper"],
          "the side typed as 'pintu kiri' (Malay: left door), a new photo shows the right door: not added", parts())

    for side in ("Right side", "RHS", "rh", "sebelah kanan"):
        out = await first_draft(photos=2, template=TEMPLATE_REPLY.replace("Rear): Front", f"Rear): {side}"),
                                shows={1: ["Headlamp (side undetermined)"], 2: ["Front Bumper"]})
        await text(out, TIME_FIX)
        AI["shows"] = {1: ["Headlamp (side undetermined)"], 2: ["Front Bumper"], 3: ["Left Headlamp"]}
        await album(out, 1, "s5")
        check(parts() == ["Headlamp (side undetermined)", "Front Bumper"],
              f"the side typed as {side!r}, the new photo says Left: not placed, not added (L3)", parts())


async def check_removal_needs_words() -> None:
    print("15. a part is taken out only when the words that name it say it is out")
    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
    AI["drop"] = "Front Bumper"
    await text(out, "door also scratched, same as the bumper")
    check(parts() == ["Bonnet"] and not session().damage_taken_out,
          "a re-read dropping the bumper the words only mention: not a removal", (parts(), session().damage_taken_out))
    AI["drop"] = None
    await text(out, MIRROR)
    check(parts() == ["Front Bumper", "Bonnet", "Left Wing Mirror"],
          "...a later damage-words read that lists it again: back", parts())

    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
    AI["drop"] = "Front Bumper"
    await text(out, "the bumper and grille are cracked")
    AI.update(drop=None, shows={2: ["Bonnet"], 3: ["Front Bumper"]})
    await text(out, TIME_FIX)
    await album(out, 1, "r2")
    check("Front Bumper" not in parts() and not session().damage_taken_out,
          "...a correction, then a new close-up of it: not re-added from the photo (it went after words), "
          "not a removal either", (parts(), session().damage_taken_out))

    for words in ("the bumper is fine now, door also scratched", "bumper tak rosak, pintu calar",
                  "please remove the front bumper"):
        out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
        AI["drop"] = "Front Bumper"
        await text(out, words)
        check(session().damage_taken_out == {"Front Bumper"}, f"{words!r}: the bumper taken out",
              session().damage_taken_out)
        AI.update(drop=None, stubborn=True, shows={1: ["Front Bumper"], 2: ["Bonnet"], 3: ["Front Bumper"]})
        await album(out, 1, "r3")
        check("Front Bumper" not in parts(), "...and it stays out through new photos", parts())

    out = await first_draft(shows={1: ["Front Bumper"], 2: ["Bonnet"], 3: ["Rear Bumper"]})
    await text(out, "the front bumper is not damaged")
    check(session().damage_taken_out == {"Front Bumper"}, "'the front bumper is not damaged': taken out",
          session().damage_taken_out)
    AI["stubborn"] = True
    await text(out, "the rear bumper is also dented badly")
    check(parts() == ["Bonnet", "Rear Bumper"] and session().damage_taken_out == {"Front Bumper"},
          "...'the rear bumper is also dented' doesn't name it: still out (L5)", (parts(), session().damage_taken_out))


async def check_unlisted_one_word_apart() -> None:
    print("16. unlisted parts one word apart are two parts")
    for old, new in (("rear wiper arm", "rear wiper blade"), ("front tow hook cover", "rear tow hook cover"),
                     ("bumper", "bumper lip")):
        out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: [OTHER + old]})
        await text(out, TIME_FIX)
        AI["shows"] = {1: ["Front Bumper"], 2: [OTHER + old], 3: [OTHER + new]}
        await album(out, 1, "o1")
        check(others() == [old, new], f"{old!r} listed, a new photo shows {new!r}: added", others())
    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: [OTHER + "rear air-vent"]})
    await text(out, TIME_FIX)
    AI["shows"] = {1: ["Front Bumper"], 3: [OTHER + "Rear Air Vent"]}
    await album(out, 1, "o2")
    check(others() == ["rear air-vent"], "'rear air-vent' and 'Rear Air Vent': one part", others())


async def check_level_set() -> None:
    print("17. only words that set a level keep the overall severity")
    out = await first_draft(photos=1, shows={1: ["Front Bumper"]})
    await text(out, "what does the severity mean?")
    await text(out, TIME_FIX)
    AI.update(shows={1: ["Front Bumper"], 2: ["Left Front Door"]}, sev={"Left Front Door": "Severe"})
    await album(out, 1, "l1")
    check(session().draft.severity_level == "Severe",
          "'what does the severity mean?' earlier, then a Severe part added: Severe", session().draft.severity_level)
    out = await first_draft(photos=1, shows={1: ["Front Bumper"]})
    AI["level"] = "Minor"
    await text(out, "Severity: minor")
    await text(out, TIME_FIX)
    AI.update(shows={1: ["Front Bumper"], 2: ["Left Wing Mirror"]}, level=None)
    await album(out, 1, "l2")
    check(parts() == ["Front Bumper", "Left Wing Mirror"] and session().draft.severity_level == "Minor",
          "'Severity: minor' (the bumper Moderate), then a Minor part added: the reporter's Minor stays",
          (parts(), session().draft.severity_level))
    out = await first_draft(photos=1, shows={1: ["Front Bumper"]}, level="Minor")
    await text(out, TIME_FIX)
    AI.update(shows={1: ["Front Bumper"], 2: ["Left Wing Mirror"]}, level=None)
    await album(out, 1, "l3")
    check(session().draft.severity_level == "Moderate",
          "an overall level below the Moderate bumper (no level set by the reporter), then a part added: Moderate",
          session().draft.severity_level)


async def check_caption_fix_survives() -> None:
    print("18. a caption fix in review survives the next message")
    out = await first_draft(facts=True)
    await text(out, "the plate is actually TST 9999")
    await photo(out, caption="Vehicle Plate: TST 5555")
    check(session().draft.vehicle_info.plate_number == "TST 5555", "the caption's plate is applied",
          session().draft.vehicle_info.plate_number)
    await text(out, TIME_FIX)
    check(session().draft.vehicle_info.plate_number == "TST 5555"
          and session().draft.incident_datetime == "2026-12-01 16:45",
          "a time correction next: still TST 5555 (it used to go back to TST 9999)",
          (session().draft.vehicle_info.plate_number, session().draft.incident_datetime))
    words = READS[-1][2]
    at = [words.find(w) for w in ("the plate is actually TST 9999", "Vehicle Plate: TST 5555", TIME_FIX)]
    check(-1 not in at and at == sorted(at), "...the AI's words have the caption's plate after the older correction",
          words)
    await text(out, "confirm")
    filed = ((last_filed() or {}).get("vehicle_info") or {}).get("plate_number")
    check(filed == "TST 5555", "...and TST 5555 is filed", filed)

    out = await first_draft()
    await text(out, TIME_FIX)
    AI["drop"] = "Bonnet"
    await photo(out, caption="Type of claim (Own damage / Third party): Third party")
    check(parts() == ["Front Bumper", "Bonnet", "Left Front Door"]
          and session().draft.insurance_details.claim_type == "Third party",
          "a claim type caption ('Own damage' in its label) isn't words about the damage: the list kept, the type set",
          (parts(), session().draft.insurance_details.claim_type))


async def check_gone_parts_not_readded() -> None:
    print("19. a part that went after words is never re-added from new photos")
    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
    AI["drop"] = "Bonnet"
    await text(out, "the bonnet was like that when I bought it")
    check(parts() == ["Front Bumper"], "words the removal cues don't know, the AI dropping the bonnet", parts())
    AI.update(drop=None)
    await text(out, TIME_FIX)
    AI.update(stubborn=True, shows={1: ["Front Bumper"], 3: ["Bonnet", "Left Front Door"]})
    await album(out, 1, "g1")
    check(parts() == ["Front Bumper", "Left Front Door"],
          "a new photo showing the bonnet and a door: the door added, the bonnet not", parts())
    check("New from your photos: Left Front Door" in last_summary(out),
          "the chat says what came from the new photos", last_summary(out))
    AI["stubborn"] = False
    await text(out, BONNET_BACK)
    check("Bonnet" in parts(), "words put the bonnet back", parts())

    for how, template in (("side Front", TEMPLATE_REPLY), ("no side", NO_SIDE_TEMPLATE)):
        out = await first_draft(photos=2, template=template, shows={1: ["Right Front Door"], 2: ["Front Bumper"]})
        AI["shows"] = {1: ["Left Front Door"], 2: ["Front Bumper"]}
        await text(out, "it's the left door, not the right one")
        await text(out, TIME_FIX)
        AI["shows"] = {1: ["Left Front Door"], 2: ["Front Bumper"], 3: ["Right Front Door"]}
        await album(out, 1, "g2")
        check(parts() == ["Left Front Door", "Front Bumper"],
              f"{how}: the side swapped by words, a new photo read as the right door: not added again", parts())
        check("New from your photos" not in last_summary(out), "...and nothing said as new", last_summary(out))

    out = await first_draft(photos=2, shows={1: ["Left Front Fender"], 2: ["Front Bumper"]})
    await text(out, TIME_FIX)
    AI["shows"] = {1: ["Left Front Fender"], 2: ["Front Bumper"], 3: ["Right Front Fender"]}
    await album(out, 1, "g3")
    check(parts() == ["Left Front Fender", "Front Bumper", "Right Front Fender"]
          and "New from your photos: Right Front Fender" in last_summary(out),
          "side Front, a new photo read as the right fender (never listed): added, and the chat says so",
          (parts(), last_summary(out)))


async def check_both_sides_and_plurals() -> None:
    print("20. both sides typed is no side; unlisted names a plural or a space apart")
    for side in ("Left/Right", "kiri/kanan"):
        out = await first_draft(photos=2, template=TEMPLATE_REPLY.replace("Rear): Front", f"Rear): {side}"),
                                shows={1: ["Left Headlamp"], 2: ["Front Bumper"]})
        await text(out, TIME_FIX)
        AI["shows"] = {1: ["Left Headlamp"], 2: ["Front Bumper"], 3: ["Right Headlamp"]}
        await album(out, 1, "b1")
        check(parts() == ["Left Headlamp", "Front Bumper", "Right Headlamp"],
              f"the side typed as {side!r}: the right headlamp a new photo shows is added", parts())
    for old, new in (("mud flap", "mud flaps"), ("mudguard", "mud guard")):
        out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: [OTHER + old]})
        await text(out, TIME_FIX)
        AI["shows"] = {1: ["Front Bumper"], 2: [OTHER + old], 3: [OTHER + new]}
        await album(out, 1, "b2")
        check(others() == [old], f"{old!r} listed, a new photo shows {new!r}: one part", others())


async def check_caption_alone_keeps_details() -> None:
    print("21. a labelled caption in review with no words before it keeps every typed detail")
    for caption, want in (
        ("Workshop: Test Body Shop", ("TST 4321", "2026-12-01 08:00", "Own damage", "Test Body Shop", "Test Requester Co")),
        ("Vehicle Plate: TST 5555", ("TST 5555", "2026-12-01 08:00", "Own damage", "Test Workshop", "Test Requester Co")),
    ):
        out = await first_draft(facts=True)
        await photo(out, caption=caption)
        check(typed() == want, f"{caption!r}, no words typed: the typed details stay, the caption's own applied", typed())
        await text(out, "confirm")
        data = last_filed() or {}
        filed = ((data.get("vehicle_info") or {}).get("plate_number"), data.get("incident_datetime"),
                 (data.get("insurance_details") or {}).get("claim_type"))
        check(filed == want[:3], "...and they are what is filed", filed)

    out = await first_draft(facts=True)
    await text(out, TIME_FIX)
    await photo(out, caption="Requested by (insurer / company): Test Second Requester")
    await photo(out, caption="Workshop: Test Body Shop")
    d = session().draft
    check((d.cover_page.requested_by, d.insurance_details.workshop_assigned) == ("Test Second Requester", "Test Body Shop"),
          "two labelled captions in a row: both pins hold (the second doesn't end the first)",
          (d.cover_page.requested_by, d.insurance_details.workshop_assigned))
    await text(out, "the plate is actually TST 7777")
    check(session().draft.vehicle_info.plate_number == "TST 7777", "...a typed correction after them still wins",
          session().draft.vehicle_info.plate_number)


async def check_ai_drop_not_blocked() -> None:
    print("22. a part the AI dropped on its own (not named by the words) isn't blocked from new photos")
    out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: ["Bonnet"]})
    AI["drop"] = "Bonnet"
    await text(out, MIRROR)
    AI["drop"] = None
    await text(out, TIME_FIX)
    AI.update(stubborn=True, shows={1: ["Front Bumper"], 3: ["Bonnet", "Left Front Door"]})
    await album(out, 1, "d1")
    check("Bonnet" in parts() and "Left Front Door" in parts(),
          "the bonnet dropped by the AI on 'also the left wing mirror is broken': a new photo of it adds it back",
          parts())

    out = await first_draft(photos=2, shows={1: ["Door (side undetermined)"], 2: ["Front Bumper"]})
    AI["drop"] = "Door (side undetermined)"
    await text(out, "the bumper is cracked badly")
    AI["drop"] = None
    await text(out, TIME_FIX)
    AI.update(stubborn=True, shows={2: ["Front Bumper"], 3: ["Left Rear Door"]})
    await album(out, 1, "d2")
    check(parts() == ["Front Bumper", "Left Rear Door"],
          "a '(side undetermined)' door the AI dropped doesn't block a new photo's Left Rear Door", parts())


async def check_hyphenated_part_names() -> None:
    print("23. a hyphenated part name names the part; a mixed one is no place")
    for key, words in (("Left Wing Mirror", "the wing-mirror is not damaged"),
                       ("Left Tail Lamp", "the left tail-lamp is fine")):
        check(flow._named(key, words) and flow._said_out(key, words),
              f"{words!r}: names {key} and takes it out", (flow._named(key, words), flow._said_out(key, words)))
        out = await first_draft(photos=2, shows={1: ["Front Bumper"], 2: [key]})
        AI["drop"] = key
        await text(out, words)
        check(session().damage_taken_out == {key}, f"...{key} taken out", session().damage_taken_out)
        AI["drop"] = None
        await text(out, TIME_FIX)
        AI.update(stubborn=True, shows={1: ["Front Bumper"], 3: [key]})
        await album(out, 1, "h1")
        check(key not in parts(), "...and a new photo of it doesn't add it back", parts())
    rear_ended = "the bumper rear-ended a lorry"
    check("rear-ended" in flow._tokens(rear_ended) and not flow._said_out("Front Bumper", rear_ended),
          "'rear-ended' stays one word: no place, no removal", flow._tokens(rear_ended))
    check(flow._named("Left Front Door", "the front-left door") and not flow._named("Left Front Door", "the front-right door"),
          "'front-left' / 'front-right' are still sides",
          (flow._named("Left Front Door", "the front-left door"), flow._named("Left Front Door", "the front-right door")))


REAR = {1: ["Boot Lid"], 2: ["Rear Bumper"], 3: ["Parking Sensor"]}


def filed_typed() -> tuple:
    """The filed report's plate, date/time and type of claim."""
    data = last_filed() or {}
    return ((data.get("vehicle_info") or {}).get("plate_number"), data.get("incident_datetime"),
            (data.get("insurance_details") or {}).get("claim_type"))


async def check_typed_details_field_by_field() -> None:
    print("24. words about the damage keep the typed details; words about a detail change only that one")
    out = await first_draft(facts=True, shows=REAR)
    check(typed() == TYPED, "first draft: the typed details, not the AI's photo reading", typed())
    await text(out, "the rear bumper is not damaged")
    check(typed() == TYPED, "'the rear bumper is not damaged': the typed plate, date/time, type of claim, workshop "
          "and requester stay (not the plate and 'Third party' the AI reads)", typed())
    await text(out, "the number plate is cracked too")
    check(typed() == TYPED, "'the number plate is cracked too' (a part, no plate typed): still the typed details",
          typed())
    await text(out, "the plate is actually TST 9999")
    check(typed() == ("TST 9999", *TYPED[1:]), "'the plate is actually TST 9999': the plate changes, nothing else",
          typed())
    await text(out, "it was third party, not own damage")
    check(typed() == ("TST 9999", TYPED[1], "Third party", *TYPED[3:]),
          "'it was third party, not own damage': the type of claim changes, the corrected plate stays", typed())
    await text(out, TIME_FIX)
    check(typed() == ("TST 9999", "2026-12-01 16:45", "Third party", *TYPED[3:]),
          "'the time was 16:45': the time changes, the earlier corrections stay", typed())
    await text(out, "confirm")
    check(filed_typed() == ("TST 9999", "2026-12-01 16:45", "Third party"), "...and they are what is filed",
          filed_typed())

    out = await first_draft(facts=True, template=TEMPLATE_REPLY.replace("Third party): Own damage",
                                                                         "Third party): Third party"))
    await text(out, "bumper belakang tak rosak")
    check(typed()[:3] == ("TST 4321", "2026-12-01 08:00", "Third party"),
          "typed 'Third party', then Malay words about the damage: the typed details stay", typed())
    await text(out, "sorry it was own damage, not third party")
    check(typed()[2] == "Own damage", "'sorry it was own damage, not third party': the AI's 'Own damage' wins",
          typed())

    print("    (M1) a plate or date given in words is kept, even when a later read forgets it")
    out = await first_draft(facts=True, shows=REAR)
    await text(out, "the plate is actually TST 9999")
    check(typed()[0] == "TST 9999" and session().vehicle_plate == "TST 9999",
          "'the plate is actually TST 9999': the draft's plate, and the reporter's plate now", typed())
    for forgot in ("TST 4321", "AIR 0001"):
        AI["plate"] = forgot
        await text(out, "the rear bumper is not damaged" if forgot == "TST 4321" else "the boot lid is dented badly")
        check(typed()[0] == "TST 9999", f"...a later damage message, the read giving {forgot}: still TST 9999",
              typed())
        check(READS[-1][1].get("vehicle plate") == "TST 9999", "...and the read was told TST 9999 as a known fact",
              READS[-1][1])
    await text(out, "it was 2026-12-02 08:00, not the 1st")
    check(typed()[1] == "2026-12-02 08:00" and session().incident_datetime == "2026-12-02 08:00",
          "'it was 2026-12-02 08:00': the date given in words is the reporter's now", typed())
    AI["when"] = "2026-11-30 10:00"
    await text(out, "the parking sensor is cracked")
    check(typed()[:2] == ("TST 9999", "2026-12-02 08:00"), "...a read forgetting both: both kept", typed())
    await text(out, "confirm")
    check(filed_typed()[:2] == ("TST 9999", "2026-12-02 08:00"), "...and they are what is filed", filed_typed())

    print("    (round 2 M2) a time given in ordinary words sticks")
    out = await first_draft(facts=True)
    await text(out, TIME_FIX)
    check(typed()[1] == "2026-12-01 16:45" and session().incident_datetime == "2026-12-01 16:45",
          "'the time was 16:45 not 08:00', the read giving 16:45: the draft's time, and the reporter's now", (
              typed(), session().incident_datetime))
    AI["when"] = "2026-12-01 08:00"
    await text(out, "the boot lid is dented")
    check(typed()[1] == "2026-12-01 16:45" and READS[-1][1].get("incident date and time") == "2026-12-01 16:45",
          "...a damage message, the read going back to 08:00: still 16:45, and the read was told 16:45",
          (typed(), READS[-1][1].get("incident date and time")))
    out = await first_draft(facts=True, when="2026-12-01 08:00")
    await text(out, TIME_FIX)
    check(session().incident_datetime == "2026-12-01 08:00" and not session().typed_pins.get("incident_datetime"),
          "'the time was 16:45 not 08:00', the read still saying 08:00 (the time the words deny): not pinned",
          (session().incident_datetime, session().typed_pins))
    out = await first_draft(facts=True, when="2026-11-30 08:00")
    await text(out, "sorry it happened yesterday")
    AI["when"] = "2026-12-01 08:00"
    await text(out, "the boot lid is dented")
    check(typed()[1] == "2026-11-30 08:00", "'it happened yesterday', the read giving the 30th: kept on the next "
          "redraft too", typed())
    out = await first_draft(facts=True, when="2026-11-29 10:00")
    await text(out, "the 2nd photo shows the boot lid")
    check(typed()[1] == "2026-12-01 08:00" and session().incident_datetime == "2026-12-01 08:00",
          "'the 2nd photo shows the boot lid' (round 2 L1): not about the date, the typed one stays", typed())

    print("    (M2, L2) story sentences don't change the type of claim; another car's plate isn't the plate")
    out = await first_draft(facts=True)
    for words in ("the third party car reversed into my rear bumper", "bumper kemek tp boot ok",
                  "dah claim insurans ke belum, bumper calar"):
        await text(out, words)
        check(typed()[2] == "Own damage", f"{words!r}: still Own damage (the AI read 'Third party')", typed())
    AI["plate"] = "WXY 1234"
    await text(out, "the other car WXY 1234 hit the boot lid")
    check(typed()[0] == "TST 4321", "'the other car WXY 1234 hit the boot lid', the read taking it as the plate: "
          "still the typed plate", typed())

    print("    (round 2 M1) a plate the words deny, or two plates, is neither taken nor pinned")
    for words in ("the plate is TST 4321 not WXY 1234", "the plate is not WXY 1234, it is TST 4321",
                  "WXY 1234 is the courtesy car plate, ours is TST 4321"):
        out = await first_draft(facts=True, plate="WXY 1234")
        await text(out, words)
        check(typed()[0] == "TST 4321" and session().vehicle_plate == "TST 4321"
              and "vehicle_plate" not in session().typed_pins,
              f"{words!r}, the read giving WXY 1234: still TST 4321, nothing pinned", (typed(), session().typed_pins))
        AI["plate"] = None
        await text(out, "the boot lid is dented")
        check(READS[-1][1].get("vehicle plate") == "TST 4321", "...and the next read is told TST 4321",
              READS[-1][1].get("vehicle plate"))

    print("    (round 2 M3) a bare type-of-claim answer counts; a kind with a noun after it doesn't")
    for words, want in (("third party", "Third party"), ("change to third party", "Third party"),
                        ("it was a third party lorry that hit us", "Own damage"),
                        ("this was third party vehicle", "Own damage")):
        out = await first_draft(facts=True)
        await text(out, words)
        check(typed()[2] == want, f"{words!r}: {want}", typed())
    out = await first_draft(facts=True)
    await text(out, "third party")
    await text(out, "make it own damage")
    check(typed()[2] == "Own damage", "'third party', then 'make it own damage': Own damage", typed())
    for words, want in (("it was the third party", "Third party"), ("not my fault, third party", "Third party"),
                        ("it was the third party that hit us", "Own damage"),
                        ("who pays, third party?", "Own damage")):
        out = await first_draft(facts=True)
        await text(out, words)
        check(typed()[2] == want, f"{words!r} (rounds 3 and 4, L4): {want}", typed())

    print("    (round 3 H1) an ordinary plate correction is taken and pinned; a denial stays in its clause")
    for words in ("wrong plate. TST 9999", "plate salah, TST 9999", "sorry wrong plate, TST 9999",
                  "plate number wrong, should be TST 9999", "salah plate, sepatutnya TST 9999",
                  "the plate TST 4321 is wrong, it's TST 9999", "parked at bay 3, plate TST 9999"):
        out = await first_draft(facts=True, plate="TST 9999")
        await text(out, words)
        AI["plate"] = "AIR 0001"
        await text(out, "the boot lid is dented")
        check(typed()[0] == "TST 9999" and session().vehicle_plate == "TST 9999",
              f"{words!r}: TST 9999, kept when a later read gives another plate", (typed(), session().vehicle_plate))
    out = await first_draft(facts=True, where="Jurong")
    first = session().draft.location
    AI["where"] = "Tampines"
    await text(out, "location salah, Tampines")
    AI["where"] = "Jurong"
    await text(out, "the boot lid is dented")
    check(first == "Jurong" and session().draft.location == "Tampines" and session().location == "Tampines",
          "'location salah, Tampines' on a draft saying Jurong: Tampines, pinned (a later read saying Jurong again "
          "doesn't undo it)", (first, session().draft.location, session().location))
    for words in ("wrong time, 16:45", "time salah, 16:45"):
        out = await first_draft(facts=True)
        await text(out, words)
        AI["when"] = "2026-12-01 08:00"
        await text(out, "the boot lid is dented")
        check(typed()[1] == "2026-12-01 16:45", f"{words!r}: 16:45, pinned (a later read saying 08:00 doesn't undo "
              "it)", typed())

    about = flow._about_field
    for name, words, ai_value, want in (
        ("vehicle_plate", "the plate is wrong, see photo 2", "AIR 0001", False),
        ("vehicle_plate", "plate tst9999 not tst 4321", "TST 9999", True),
        ("vehicle_plate", "Vehicle Plate: TST 5555", "TST 5555", True),
        ("vehicle_plate", "TST 9999 is the right plate", "TST 9999", True),
        ("vehicle_plate", "the rear bumper is not damaged", "AIR 0001", False),
        ("vehicle_plate", "the other car WXY 1234 hit the boot lid", "WXY 1234", False),
        ("claim_type", "it's OD not TP", "Own damage", True),
        ("claim_type", "it was third party, not own damage", "Third party", True),
        ("claim_type", "claim should be own damage", "Own damage", True),
        ("claim_type", "Type of claim: Third party", "Third party", True),
        ("claim_type", "bukan own damage", "Third party", True),
        ("claim_type", "claim pihak ketiga", "Third party", True),
        ("claim_type", "TP claim", "Third party", True),
        ("claim_type", "the rear bumper is not damaged", "Third party", False),
        ("claim_type", "pihak ketiga punya kereta langgar", "Third party", False),
        ("claim_type", "the third party car reversed into my rear bumper", "Third party", False),
        ("claim_type", "TP car hit my rear bumper", "Third party", False),
        ("claim_type", "bumper kemek tp boot ok", "Third party", False),
        ("claim_type", "dah claim insurans ke belum", "Third party", False),
        ("incident_datetime", "it happened at 4.45pm", "2026-12-01 16:45", True),
        ("incident_datetime", "kejadian semalam pukul 5 petang", "2026-11-30 17:00", True),
        ("incident_datetime", "it was the 2nd, not the 1st", "2026-12-02 08:00", True),
        ("incident_datetime", "sorry wrong day, it was the 2nd", "2026-12-02 08:00", True),
        ("incident_datetime", "it happened 2 days ago", "2026-11-29 08:00", True),
        ("incident_datetime", "accident was last week", "2026-11-24 08:00", True),
        ("incident_datetime", "semalam", "2026-11-30 08:00", True),
        ("incident_datetime", "minggu lepas", "2026-11-24 08:00", True),
        ("incident_datetime", "kejadian 2 hari lepas", "2026-11-29 08:00", True),
        ("incident_datetime", "the time was 5pm", "2026-12-01 17:00", True),
        ("incident_datetime", "masa kejadian 3 petang", "2026-12-01 15:00", True),
        ("incident_datetime", "jam 3 petang", "2026-12-01 15:00", True),
        ("incident_datetime", "the door in P04 is dented", "2026-11-30 10:00", False),
        ("incident_datetime", "at the same time the boot lid got hit", "2026-11-30 10:00", False),
        ("incident_datetime", "I took the photos today", "2026-11-30 10:00", False),
        ("incident_datetime", "this morning I noticed the boot lid is dented", "2026-11-30 10:00", False),
        ("incident_datetime", "the boot lid jam, cannot open", "2026-11-30 10:00", False),
        ("incident_datetime", "masa parking bumper kena tiang", "2026-11-30 10:00", False),
        ("incident_datetime", "the date stamp on the photo is wrong", "2026-11-30 10:00", False),
        ("incident_datetime", "the scratch is 1.50m long", "2026-11-30 10:00", False),
        ("incident_datetime", "the dent is 2cm deep", "2026-11-30 10:00", False),
        ("location", "actually it was Jurong West", "Jurong West", True),
        ("location", "the bonnet is scratched", "Read off a sign", False),
        ("workshop_name", "send it to another bengkel", "Sign Shop Garage", True),
        ("workshop_name", "the boot lid is dented", "Sign Shop Garage", False),
        ("requested_by", "requested by a different company", "Logo On The Van", True),
        # Round 2 M1: a denied plate, or two plates, isn't given.
        ("vehicle_plate", "the plate is TST 4321 not WXY 1234", "WXY 1234", False),
        ("vehicle_plate", "the plate is not WXY 1234, it is TST 4321", "WXY 1234", False),
        ("vehicle_plate", "WXY 1234 is the courtesy car plate, ours is TST 4321", "WXY 1234", False),
        ("vehicle_plate", "WXY 1234 is wrong, the plate is TST 4321", "WXY 1234", False),
        ("vehicle_plate", "the plate is TST 4321 not WXY 1234", "TST 4321", True),
        ("vehicle_plate", "plate is WXY 1234, photo P05 at 5pm", "WXY 1234", True),
        # Round 3 H1: a denial doesn't cross ".,;:!?"; "bay 3" is no plate.
        ("vehicle_plate", "wrong plate. TST 9999", "TST 9999", True),
        ("vehicle_plate", "plate salah, TST 9999", "TST 9999", True),
        ("vehicle_plate", "sorry wrong plate, TST 9999", "TST 9999", True),
        ("vehicle_plate", "plate number wrong, should be TST 9999", "TST 9999", True),
        ("vehicle_plate", "salah plate, sepatutnya TST 9999", "TST 9999", True),
        ("vehicle_plate", "the plate TST 4321 is wrong, it's TST 9999", "TST 9999", True),
        ("vehicle_plate", "parked at bay 3, plate TST 9999", "TST 9999", True),
        ("vehicle_plate", "parked at level B2, plate TST 9999", "TST 9999", True),
        ("vehicle_plate", "lot 5, unit 4, car 2, plate TST 9999", "TST 9999", True),
        ("vehicle_plate", "the plate TST 4321 is wrong, it's TST 9999", "TST 4321", False),
        ("claim_type", "it was the third party", "Third party", True),
        ("claim_type", "not my fault, third party", "Third party", True),
        ("claim_type", "it was the third party that hit us", "Third party", False),
        ("claim_type", "bumper kemek, tp", "Third party", False),
        # Round 4 L4: a clause asking it; a road's name after the plate.
        ("claim_type", "who pays, third party?", "Third party", False),
        ("claim_type", "third party?", "Third party", False),
        ("claim_type", "it was third party? no, own damage", "Own damage", True),
        ("vehicle_plate", "plate TST 9999 jalan SS2", "TST 9999", True),
        ("vehicle_plate", "plate TST 9999, lorong AB 3", "TST 9999", True),
        ("vehicle_plate", "plate TST 9999 at taman TTD 5", "TST 9999", True),
        # Round 2 M3: bare answers count; a kind with a noun after it doesn't.
        ("claim_type", "third party", "Third party", True),
        ("claim_type", "own damage", "Own damage", True),
        ("claim_type", "OD", "Own damage", True),
        ("claim_type", "it's own damage", "Own damage", True),
        ("claim_type", "change to third party", "Third party", True),
        ("claim_type", "make it own damage", "Own damage", True),
        ("claim_type", "it was a third party lorry that hit us", "Third party", False),
        ("claim_type", "this was third party vehicle", "Third party", False),
        ("claim_type", "the other car is not third party insured", "Third party", False),
        ("claim_type", "the third party's car hit us", "Third party", False),
        # Round 2 L1: no ordinal before a noun, bare day/hari, fraction or length.
        ("incident_datetime", "the 2nd photo shows the bumper", "2026-11-30 10:00", False),
        ("incident_datetime", "the 3rd door", "2026-11-30 10:00", False),
        ("incident_datetime", "the 1st and 2nd photos are blurry", "2026-11-30 10:00", False),
        ("incident_datetime", "the photos were taken the next day", "2026-11-30 10:00", False),
        ("incident_datetime", "hari ni saya hantar gambar lagi", "2026-11-30 10:00", False),
        ("incident_datetime", "rear bumper 2/3 cracked", "2026-11-30 10:00", False),
        ("incident_datetime", "photo 1/2", "2026-11-30 10:00", False),
        ("incident_datetime", "the scratch is 12.30 inches", "2026-11-30 10:00", False),
        ("incident_datetime", "a crack 2.30 cm long", "2026-11-30 10:00", False),
        ("incident_datetime", "a dent 3.50 mm deep", "2026-11-30 10:00", False),
        ("incident_datetime", "it was on the 2nd", "2026-12-02 08:00", True),
        ("incident_datetime", "the 2nd of December", "2026-12-02 08:00", True),
        ("incident_datetime", "2nd Dec", "2026-12-02 08:00", True),
        ("incident_datetime", "it was on 2/12", "2026-12-02 08:00", True),
        ("incident_datetime", "at 12.30 in the morning", "2026-12-01 00:30", True),
        ("incident_datetime", "what day was it, the 2nd", "2026-12-02 08:00", True),
    ):
        check(about(name, words, ai_value) == want, f"{words!r} is{'' if want else ' not'} about {name}",
              about(name, words, ai_value))


async def check_words_take_parts_out() -> None:
    print("25. words that firmly say a part the re-read kept is out: the chat asks, and only a Yes takes it off")
    out = await first_draft(shows=REAR, stubborn=True)
    check(parts() == ["Boot Lid", "Rear Bumper", "Parking Sensor"], "first draft: the 3 parts", parts())
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    check(parts() == ["Boot Lid", "Rear Bumper", "Parking Sensor"] and not session().damage_taken_out,
          "'the rear bumper is not damaged', the re-read keeping it: still listed (words alone take nothing off)",
          (parts(), session().damage_taken_out))
    check([(said, labels) for said, labels, _ in asked]
          == [("Take Rear Bumper off the list?", [tg.REMOVE_YES, tg.REMOVE_NO])],
          "...the chat asks 'Take Rear Bumper off the list?' [✅ Yes, remove] [No, keep it], after the summary",
          asked)
    check(bool(out.sent) and out.sent.index(asked[0][0]) > out.sent.index(last_summary(out)) if asked else False,
          "...the question comes after the redraft's summary", out.sent[-3:])
    yes, no = asked[0][2] if asked else ("", "")
    check(all(len(data.encode()) <= 64 and data.startswith(tg.REMOVE_TAP) and "Bumper" not in data
              for data in (yes, no)), "...its buttons' data short (64 bytes at most) and without the part's name",
          (yes, no))
    reads, said, edited = len(READS), len(out.sent), len(out.edits)
    await tap(out, yes)
    check(parts() == ["Boot Lid", "Parking Sensor"] and session().draft.damaged_parts == parts(),
          "Yes: off the list (damaged_parts too)", (parts(), session().draft.damaged_parts))
    check(session().damage_taken_out == {"Rear Bumper"} and "Rear Bumper" in session().damage_gone
          and set(session().removed_by_tap) == {"Rear Bumper"},
          "...recorded as taken out, by a tap", (session().damage_taken_out, session().damage_gone))
    answered = edits(out, edited)
    undo = answered[0][2][0] if answered and answered[0][2] else ""
    check(len(READS) == reads and [(said, labels) for said, labels, _ in answered]
          == [("Removed: Rear Bumper", [tg.REMOVE_UNDO])] and len(undo.encode()) <= 64,
          "...no AI call; the question becomes 'Removed: Rear Bumper' [↩ Undo] in place", answered)
    check(out.sent[said:] == [] and out.summary_edits[-1:] and out.summary_edits[-1][0] == summary_id(out)
          and "Rear Bumper" not in shown_summary(out) and "Boot Lid" in shown_summary(out)
          and summary_buttons(out)[:1] == ["confirm"],
          "...and the summary with the Confirm button edited in place, without it (no new message: round 4 L1)",
          (out.sent[said:], out.summary_edits[-1:]))
    said = len(out.sent)
    await tap(out, yes)
    check(out.sent[said:] == [] and out.toasts[-1:] == [tg.REMOVE_ANSWERED] and parts() == ["Boot Lid", "Parking Sensor"],
          "a second tap on Yes: 'Already answered.' (a toast), nothing more", (out.sent[said:], out.toasts))
    said, edited = len(out.sent), len(out.edits)
    await tap(out, undo)
    check(parts() == ["Boot Lid", "Rear Bumper", "Parking Sensor"] and session().draft.damaged_parts == parts()
          and not session().damage_taken_out and not session().damage_gone and not session().removed_by_tap,
          "↩ Undo: back where it was, no longer taken out", (parts(), session().damage_taken_out))
    check([said for said, _, _ in edits(out, edited)] == ["Put back: Rear Bumper"]
          and out.sent[said:] == [] and "Rear Bumper" in shown_summary(out),
          "...the question says 'Put back: Rear Bumper', and the summary is edited in place with it",
          (edits(out, edited), out.sent[said:]))
    await tap(out, undo)
    check(out.toasts[-1:] == [tg.REMOVE_ANSWERED] and "Rear Bumper" in parts(), "a second Undo: 'Already answered.'",
          out.toasts)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    await tap(out, asked[0][2][0] if asked else "")
    check("Rear Bumper" not in parts(), "said again, Yes: off again", parts())
    for words in ("the boot lid dent is bigger than the rear bumper one", "the boot lid is near the rear bumper",
                  "the rear bumper is fine"):
        sent = len(out.markups)
        await text(out, words)
        check(parts() == ["Boot Lid", "Parking Sensor"] and session().damage_taken_out == {"Rear Bumper"}
              and not questions(out, sent), f"{words!r}, the re-read listing it again: still off, nothing asked "
              "(round 3 M1; third review L4)", (parts(), session().damage_taken_out))
    # The bumper seen only in the new photo now (P04).
    AI["shows"] = {1: ["Boot Lid"], 3: ["Parking Sensor"], 4: ["Rear Bumper", "Left Tail Lamp"]}
    await album(out, 1, "f2a")
    check(parts() == ["Boot Lid", "Parking Sensor", "Left Tail Lamp"],
          "a new photo showing the rear bumper and a tail lamp: the lamp added, the bumper stays off", parts())
    await text(out, "the parking sensor is cracked, same as the boot lid")
    check(parts() == ["Boot Lid", "Parking Sensor", "Left Tail Lamp"],
          "'..., same as the boot lid' only mentions it: kept (and the bumper still off)", parts())
    sent = len(out.markups)
    await text(out, "actually the rear bumper is damaged, put it back")
    back = returns(out, sent)
    check("Rear Bumper" not in parts() and session().damage_taken_out == {"Rear Bumper"}
          and [(said, labels) for said, labels, _ in back]
          == [("Put Rear Bumper back on the list?", [tg.RETURN_YES, tg.RETURN_NO])],
          "'actually the rear bumper is damaged, put it back': still off; the chat asks 'Put Rear Bumper back on "
          "the list?' [✅ Yes, put back] [No, leave it off] (round 4 H1)", (parts(), back))
    said, edited = len(out.sent), len(out.edits)
    await tap(out, back[0][2][0] if back else "")
    check(sorted(parts()) == sorted(["Boot Lid", "Rear Bumper", "Parking Sensor", "Left Tail Lamp"])
          and not session().damage_taken_out and not session().removed_by_tap
          and [said for said, _, _ in edits(out, edited)] == ["Put back: Rear Bumper"]
          and out.sent[said:] == [] and "Rear Bumper" in shown_summary(out),
          "...Yes: back on the list, 'Put back: Rear Bumper', the summary edited in place",
          (parts(), session().damage_taken_out, edits(out, edited)))

    print("    (round 4 H1) words never put a part a tap took off back: they ask; Undo on an earlier draft's question")
    for words in ("put back the rear bumper", "don't remove the rear bumper", "jangan buang bumper belakang",
                  "the rear bumper is not fine, it is dented", "actually the rear bumper is damaged, put it back"):
        for drop in ("Rear Bumper", None):
            out = await first_draft(shows=REAR, stubborn=True)
            sent = len(out.markups)
            await text(out, "the rear bumper is not damaged")
            asked = questions(out, sent)
            await tap(out, asked[0][2][0] if asked else "")
            AI["drop"] = drop
            sent = len(out.markups)
            await text(out, words)
            AI["drop"] = None
            back = returns(out, sent)
            check(parts() == ["Boot Lid", "Parking Sensor"] and [said for said, _, _ in back]
                  == ["Put Rear Bumper back on the list?"], f"{words!r}, the re-read {'leaving it out' if drop else
                  'listing it'}: still off, and asked", (parts(), back))
            await tap(out, back[0][2][0] if back else "")
            check(parts() == ["Boot Lid", "Rear Bumper", "Parking Sensor"] and not session().removed_by_tap
                  and "Rear Bumper" not in session().damage_taken_out, "...Yes: back on the list where it was",
                  (parts(), session().removed_by_tap))
    out = await first_draft(shows=REAR, stubborn=True)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    await tap(out, asked[0][2][0] if asked else "")
    sent = len(out.markups)
    await text(out, "the rear bumper is damaged")
    back = returns(out, sent)
    said, edited, shown = len(out.sent), len(out.edits), len(out.summary_edits)
    await tap(out, back[0][2][1] if back else "")
    check(parts() == ["Boot Lid", "Parking Sensor"] and session().damage_taken_out == {"Rear Bumper"}
          and [said for said, _, _ in edits(out, edited)] == ["Left off: Rear Bumper"] and out.sent[said:] == []
          and len(out.summary_edits) == shown, "'the rear bumper is damaged', No: it stays off, 'Left off: Rear "
          "Bumper', the summary as it was", (parts(), edits(out, edited)))
    await tap(out, back[0][2][1] if back else "")
    check(out.toasts[-1:] == [tg.REMOVE_ANSWERED], "...a second No: 'Already answered.'", out.toasts)
    sent = len(out.markups)
    await text(out, "the time was 16:45")
    check(not returns(out, sent) and "Rear Bumper" not in parts(), "...a later message not about it: not asked again",
          returns(out, sent))
    for words in ("don't put the rear bumper back", "don't add the rear bumper back",
                  "no need to put back the rear bumper", "jangan masukkan balik rear bumper",
                  "keep the rear bumper off the list", "please keep rear bumper out of the report",
                  "the rear bumper scratch was there before", "rear bumper was dented last year, not this accident"):
        sent = len(out.markups)
        await text(out, words)
        check(parts() == ["Boot Lid", "Parking Sensor"] and not returns(out, sent) and not questions(out, sent),
              f"{words!r} (the re-read listing it again): stays off, nothing asked", (parts(), returns(out, sent)))
    out = await first_draft(shows=REAR, stubborn=True)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    edited = len(out.edits)
    await tap(out, asked[0][2][0] if asked else "")
    answered = edits(out, edited)
    undo = answered[0][2][0] if answered and answered[0][2] else ""
    await text(out, "the boot lid is dented")
    said = len(out.sent)
    await tap(out, undo)
    check("Rear Bumper" not in parts() and out.sent[said:] == [tg.REMOVE_STALE],
          "an Undo after a newer draft: nothing changes, 'That list has changed'", (parts(), out.sent[said:]))

    print("    No keeps it; asked again only on new words; a tap on an earlier draft's question")
    out = await first_draft(shows=REAR, stubborn=True)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    said, edited = len(out.sent), len(out.edits)
    await tap(out, asked[0][2][1] if asked else "")
    check("Rear Bumper" in parts() and not session().damage_taken_out and out.sent[said:] == []
          and [(said, labels) for said, labels, _ in edits(out, edited)] == [("Kept: Rear Bumper", [])],
          "No: kept; the question becomes 'Kept: Rear Bumper' in place, no summary (nothing changed)",
          (parts(), out.sent[said:], edits(out, edited)))
    sent = len(out.markups)
    await text(out, TIME_FIX)
    check(not questions(out, sent) and "Rear Bumper" in parts(), "...a later redraft (a time fix): not asked again",
          questions(out, sent))
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    check([said for said, _, _ in asked] == ["Take Rear Bumper off the list?"],
          "...new words saying it again: asked again", asked)
    said = len(out.sent)
    await tap(out, f"{tg.REMOVE_TAP}{session().removal_round}:\u00b2:y")
    check("Rear Bumper" in parts() and out.sent[said:] == [tg.REMOVE_STALE],
          "a tap whose index is '\u00b2' (round 3 L2): no error, nothing changes", out.sent[said:])
    await text(out, "the boot lid is dented")
    said = len(out.sent)
    await tap(out, asked[0][2][0] if asked else "rm:x:0:y")
    check("Rear Bumper" in parts() and not session().damage_taken_out and out.sent[said:] == [tg.REMOVE_STALE],
          "a Yes on the question of a draft since redrafted: nothing taken off, 'That list has changed'",
          (parts(), out.sent[said:]))
    said = len(out.sent)
    await tap(out, "rm:")
    check("Rear Bumper" in parts() and out.sent[said:] == [tg.REMOVE_STALE], "a malformed tap: nothing changes",
          out.sent[said:])

    print("    at most 3 questions; each answered in place; the summary edited in place after each change")
    out = await first_draft(shows={1: ["Rear Bumper", "Boot Lid"], 2: ["Parking Sensor", "Bonnet"],
                                   3: ["Left Tail Lamp"]}, stubborn=True)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged. the boot lid is not damaged. the parking sensor is not damaged. "
                    "the bonnet is not damaged")
    asked = questions(out, sent)
    check([said for said, _, _ in asked] == ["Take Rear Bumper off the list?", "Take Boot Lid off the list?",
                                             "Take Parking Sensor off the list?"] and len(parts()) == 5,
          "4 parts said out in one message: 3 questions, in the list's order, nothing off yet", (asked, parts()))
    check(all(len(data.encode()) <= 64 for _, _, both in asked for data in both),
          "...every button's data 64 bytes at most", [data for _, _, both in asked for data in both])
    said, edited, shown = len(out.sent), len(out.edits), len(out.summary_edits)
    if len(asked) == 3:
        await tap(out, asked[2][2][0])
        check(out.sent[said:] == [] and "Parking Sensor" not in shown_summary(out) and "Boot Lid" in shown_summary(out),
              "...one Yes, two still open: the summary already edited without the sensor (round 4 L1)",
              (out.sent[said:], shown_summary(out)))
        await tap(out, asked[1][2][0])
        await tap(out, asked[0][2][1])
    check(parts() == ["Rear Bumper", "Bonnet", "Left Tail Lamp"],
          "Yes to the 3rd and 2nd, No to the 1st: the sensor and boot lid off, the bumper kept", parts())
    check([said for said, _, _ in edits(out, edited)]
          == ["Removed: Parking Sensor", "Removed: Boot Lid", "Kept: Rear Bumper"]
          and out.sent[said:] == [] and len(out.summary_edits) == shown + 2 and "Boot Lid" not in shown_summary(out),
          "...each question edited in place, the summary edited once per Yes, no new message",
          (edits(out, edited), out.sent[said:], len(out.summary_edits) - shown))
    out = await first_draft(shows=REAR, stubborn=True)
    AI["shows"] = {**REAR, 4: ["Left Tail Lamp"]}
    sent = len(out.markups)
    await album(out, 1, "f4l", caption="bonet belakang tak rosak")
    asked = questions(out, sent)
    check("New from your photos: Left Tail Lamp" in last_summary(out)
          and [said for said, _, _ in asked] == ["Take Boot Lid off the list?"],
          "a new photo, 'bonet belakang tak rosak': the new part named, the boot lid asked about",
          (last_summary(out), asked))
    await tap(out, asked[0][2][0] if asked else "")
    check("New from your photos: Left Tail Lamp" in shown_summary(out) and "Boot Lid" not in shown_summary(out),
          "...Yes: the summary edited in place keeps its 'New from your photos' line", shown_summary(out))
    out = await first_draft(shows=REAR, stubborn=True)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    out.fail_summary_edit = True
    said = len(out.sent)
    await tap(out, asked[0][2][0] if asked else "")
    check(out.sent[said:] == [last_summary(out)] and "Rear Bumper" not in last_summary(out)
          and session().summary_message.get("message_id") == summary_id(out),
          "the summary can't be edited (too old): ONE new summary without it, and it is the one edited next",
          (out.sent[said:], session().summary_message))
    out.fail_summary_edit = False
    undo = edits(out)[-1][2][0] if edits(out) and edits(out)[-1][2] else ""
    said = len(out.sent)
    await tap(out, undo)
    check(out.sent[said:] == [] and out.summary_edits[-1:] and out.summary_edits[-1][0] == summary_id(out)
          and "Rear Bumper" in shown_summary(out), "...Undo: that new summary edited in place", out.summary_edits[-1:])

    out = await first_draft(shows={**REAR, 1: ["Front Bumper"]}, stubborn=True)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged, the front bumper is")
    check([said for said, _, _ in questions(out, sent)] == ["Take Rear Bumper off the list?"],
          "'the rear bumper is not damaged, the front bumper is': asked about the rear one only", questions(out, sent))

    out = await first_draft(shows=REAR, stubborn=True)
    AI["fail"] = 1
    await text(out, "the rear bumper is not damaged")
    sent = len(out.markups)
    await text(out, "sorry, the rear bumper is damaged after all")
    check("Rear Bumper" in parts() and not session().damage_taken_out and not questions(out, sent),
          "'not damaged' (its redraft failed), then 'the rear bumper is damaged after all': the latest words win, "
          "nothing asked", (parts(), session().damage_taken_out))

    print("    (round 3 L3) 'A and B are not damaged' asks about both; a question that can't be sent")
    out = await first_draft(shows=REAR, stubborn=True)
    sent = len(out.markups)
    await text(out, "the rear bumper and boot lid are not damaged")
    check(sorted(said for said, _, _ in questions(out, sent))
          == ["Take Boot Lid off the list?", "Take Rear Bumper off the list?"],
          "'the rear bumper and boot lid are not damaged': one question each", questions(out, sent))
    out = await first_draft(shows=REAR, stubborn=True)
    out.fail_prefix = "Take "
    reads = len(READS)
    await text(out, "the rear bumper is not damaged")
    check(len(READS) == reads + 1 and session().removal_asks == ["Rear Bumper"] and "Rear Bumper" in parts()
          and out.sent[-1] == last_summary(out) and session().removal_answers == {0: "n"},
          "the question can't be sent: the redraft is still stored and shown, nothing taken off, the question "
          "counted as answered No (round 4 L1)", (session().removal_asks, out.sent[-1:], session().removal_answers))

    print("    (round 2) words that aren't a removal ask nothing in the chat")
    out = await first_draft(shows=REAR, stubborn=True)
    for words in ("don't remove the rear bumper", "no need to remove the rear bumper", "jangan buang bumper belakang",
                  "why remove the rear bumper", "workshop will remove the rear bumper", "no rear bumper photo yet",
                  "is the rear bumper ok"):
        sent = len(out.markups)
        await text(out, words)
        check(parts() == ["Boot Lid", "Rear Bumper", "Parking Sensor"] and not questions(out, sent),
              f"{words!r}: the bumper stays, nothing asked", (parts(), questions(out, sent)))
    out = await first_draft(shows={1: ["Rear Number Plate"], 2: ["Rear Bumper"]}, stubborn=True)
    sent = len(out.markups)
    await text(out, "plate number ok, the time is wrong")
    check(parts() == ["Rear Number Plate", "Rear Bumper"] and not questions(out, sent),
          "'plate number ok, the time is wrong' (round 2 L3): about the plate field, nothing asked",
          (parts(), questions(out, sent)))
    out = await first_draft(shows={1: ["Bonnet"], 2: ["Front Bumper"], 3: ["Boot Lid"]}, stubborn=True)
    sent = len(out.markups)
    await text(out, "bonet belakang tak rosak")
    asked = questions(out, sent)
    check([said for said, _, _ in asked] == ["Take Boot Lid off the list?"],
          "'bonet belakang tak rosak' (round 2 M4): asks about the Boot Lid, not the Bonnet", asked)
    await tap(out, asked[0][2][0] if asked else "")
    check(parts() == ["Bonnet", "Front Bumper"], "...Yes: the boot lid off, the bonnet kept", parts())

    print("    (H1, round 2) only words FIRMLY out ask about a part the re-read kept")
    listed = ["Rear Bumper", "Boot Lid", "Bonnet"]
    for words, stays in (
        ("the rear bumper is not damaged, just scratched", "Rear Bumper"),
        ("the rear bumper is not broken, only scratched", "Rear Bumper"),
        ("the rear bumper is ok, just a small scratch", "Rear Bumper"),
        ("bumper bukan kemek, calar je", "Rear Bumper"),
        ("bumper belakang takde calar, cuma kemek", "Rear Bumper"),
        ("no dent on the rear bumper, only scratches", "Rear Bumper"),
        ("rear bumper ok la, sikit calar je", "Rear Bumper"),
        ("the rear bumper structure is fine but the paint is scratched", "Rear Bumper"),
        ("bumper tak rosak teruk, calar sikit", "Rear Bumper"),
        ("bumper tak rosak teruk", "Rear Bumper"),
        ("bumper isn't damaged much", "Rear Bumper"),
        ("the bumper wasn't hit hard but it cracked", "Rear Bumper"),
        ("the bumper is not damaged as badly as the boot lid", "Rear Bumper"),
        ("the bumper had an old scratch, now cracked", "Rear Bumper"),
        ("bumper ada calar lama dan kemek baru", "Rear Bumper"),
        ("calar lama dan kemek baru pada bumper", "Rear Bumper"),
        ("the bumper scratch is pre-existing but the dent is new", "Rear Bumper"),
        ("nothing wrong except the rear bumper", "Rear Bumper"),
        ("the rear bumper has no other damage besides the crack", "Rear Bumper"),
        ("the bumper was not hit and the bonnet is dented", "Bonnet"),
        ("remove the bumper and add the bonnet", "Bonnet"),
        ("ignore the bumper and look at the bonnet", "Bonnet"),
        ("is the rear bumper ok?", "Rear Bumper"),
        ("please remove the sticker on the rear bumper photo", "Rear Bumper"),
        ("same as the rear bumper, the boot lid is dented", "Rear Bumper"),
    ):
        check(stays not in asked_about(listed, words), f"{words!r}: nothing asked about {stays}",
              asked_about(listed, words))
    for words in (
        # Round 2 H1: told not to remove it, asked why, or someone will.
        "don't remove the rear bumper", "dont remove rear bumper", "do not remove the rear bumper",
        "no need to remove the rear bumper", "please don't delete the rear bumper", "jangan buang bumper belakang",
        "tak payah buang bumper belakang", "tak perlu buang bumper belakang", "don't take the rear bumper off the list",
        "why remove the rear bumper", "why did you remove the rear bumper", "should i remove the rear bumper",
        "can remove rear bumper or not", "need to remove the rear bumper first", "workshop will remove the rear bumper",
        "have to remove the rear bumper and replace the sensor",
        # Round 2 L2: about a photo or a sticker of it, a question with no "?", a fit problem.
        "no rear bumper photo yet", "the rear bumper photo is ok", "ignore the rear bumper photo, it's blurry",
        "remove the rear bumper sticker", "is the rear bumper ok", "rear bumper ok or not", "rear bumper ok ah",
        "rear bumper ok ke", "rear bumper ok tak", "rear bumper misaligned otherwise fine",
    ):
        check(asked_about(listed, words) == [], f"{words!r}: nothing asked", asked_about(listed, words))
    for words, gone in (
        ("the rear bumper is not damaged", "Rear Bumper"),
        ("the bumper is fine", "Rear Bumper"),
        ("rear bumper ok", "Rear Bumper"),
        ("bumper tak rosak", "Rear Bumper"),
        ("bumper belakang tak rosak", "Rear Bumper"),
        ("rear bumper tiada kerosakan", "Rear Bumper"),
        ("rear bumper not affected", "Rear Bumper"),
        ("not the rear bumper", "Rear Bumper"),
        ("Rear bumper: not damaged", "Rear Bumper"),
        ("please remove the rear bumper", "Rear Bumper"),
        ("can you remove the rear bumper", "Rear Bumper"),
        ("remove the rear bumper from the list", "Rear Bumper"),
        ("buang bumper belakang", "Rear Bumper"),
        ("bumper belakang tu buang", "Rear Bumper"),
        ("the rear bumper is not damaged, the boot lid is dented", "Rear Bumper"),
        ("the bumper was not hit and the bonnet is dented", "Rear Bumper"),
        ("the rear bumper was not hit and is not damaged", "Rear Bumper"),
        ("the boot lid is fine, no damage", "Boot Lid"),
        ("the bonnet is not damaged", "Bonnet"),
        ("take out the rear bumper", "Rear Bumper"),
        ("take the rear bumper off", "Rear Bumper"),
        ("please take off the rear bumper", "Rear Bumper"),
    ):
        check(asked_about(listed, words) == [gone], f"{words!r}: asked about {gone} only", asked_about(listed, words))
    for words, want in (
        ("the rear bumper and boot lid are not damaged", ["Rear Bumper", "Boot Lid"]),
        ("bumper belakang dan boot lid tak rosak", ["Rear Bumper", "Boot Lid"]),
        ("the rear bumper, boot lid and bonnet are fine", ["Rear Bumper", "Boot Lid", "Bonnet"]),
        ("the rear bumper is dented and the boot lid is not damaged", ["Boot Lid"]),
        ("take out the rear bumper to fix the sensor", []),
        ("the workshop will take out the rear bumper", []),
        ("don't take out the rear bumper", []),
    ):
        check(asked_about(listed, words) == want, f"{words!r} (round 3 L3): asked about {want or 'nothing'}",
              asked_about(listed, words))
    for words in ("the rear bumper x ok", "the rear bumper is not really fine", "rear bumper tak berapa ok",
                  "rear bumper bukan ok", "the rear bumper is never fine", "the rear bumper is not  fine",
                  "take out the rear bumper for painting", "take out the rear bumper to paint",
                  "take out the rear bumper for repair", "take out the rear bumper for respray",
                  "take the rear bumper off for repainting"):
        check(asked_about(listed, words) == [], f"{words!r} (round 4 L2/L3): asked about nothing",
              asked_about(listed, words))
    check(asked_about(["Left Front Door", "Front Bumper"], "pintu depan kiri tak rosak") == ["Left Front Door"],
          "'pintu depan kiri tak rosak' (Malay): asked about the Left Front Door",
          asked_about(["Left Front Door", "Front Bumper"], "pintu depan kiri tak rosak"))
    for words, want in (("plate number ok", []), ("plate number ok, the time is wrong", []),
                        ("the plate is correct", []), ("rear number plate not damaged", ["Rear Number Plate"])):
        check(asked_about(["Rear Number Plate", "Rear Bumper"], words) == want,
              f"{words!r} (round 2 L3): {'asked about the number plate' if want else 'nothing asked'}",
              asked_about(["Rear Number Plate", "Rear Bumper"], words))
    for words, want in (("bonet belakang tak rosak", ["Boot Lid"]), ("bonet belakang ok", ["Boot Lid"]),
                        ("rear bonnet not damaged", ["Boot Lid"]), ("the bonnet is not damaged", ["Bonnet"]),
                        ("bonet tak rosak", ["Bonnet"])):
        check(asked_about(["Bonnet", "Front Bumper", "Boot Lid"], words) == want,
              f"{words!r} (round 2 M4): asked about {want[0]}", asked_about(["Bonnet", "Front Bumper", "Boot Lid"], words))

    print("    (H2) a part is named for a question by every word of its name")
    for listed, words, gone in (
        (["Rear Bumper", "Rear Bumper Beam", "Left Rear Bumper Reflector"], "the rear bumper is not damaged",
         ["Rear Bumper"]),
        (["Boot Lid", "Boot Lid Lock", "Boot Lid Hinge", "Left Boot Lid Lamp"], "the boot lid is fine", ["Boot Lid"]),
        (["Left Front Door", "Left Front Door Glass"], "the left front door is ok", ["Left Front Door"]),
        (["Left Front Door", "Right Front Door", "Door (side undetermined)"], "the door is not damaged", []),
        (["Front Bumper", "Rear Bumper"], "the bumper is fine", []),
        (["Rear Bumper", "Rear Bumper Beam"], "the rear bumper beam is fine", ["Rear Bumper Beam"]),
        (["Rear Bumper", "Boot Lid"], "the rear bumper beam is fine", []),
        (["Left Front Door", "Front Bumper"], "the door is not damaged", ["Left Front Door"]),
    ):
        check(asked_about(listed, words) == gone, f"{listed} and {words!r}: asked about {gone or 'nothing'}",
              asked_about(listed, words))
    out = await first_draft(shows={1: ["Rear Bumper", "Rear Bumper Beam"], 2: ["Left Rear Bumper Reflector"],
                                   3: ["Boot Lid"]}, stubborn=True)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    await tap(out, asked[0][2][0] if asked else "")
    check([said for said, _, _ in asked] == ["Take Rear Bumper off the list?"]
          and parts() == ["Rear Bumper Beam", "Left Rear Bumper Reflector", "Boot Lid"]
          and session().damage_taken_out == {"Rear Bumper"},
          "in the chat: 'the rear bumper is not damaged' asks about the bumper only; Yes takes off just it",
          (asked, parts(), session().damage_taken_out))

    print("    (L1) after a Yes, the overall severity comes down to the parts left")
    for said, want in ((None, "Minor"), ("Severity: severe", "Severe")):
        out = await first_draft(shows={1: ["Rear Bumper"], 2: ["Boot Lid"]}, stubborn=True,
                                sev={"Rear Bumper": "Severe", "Boot Lid": "Minor"})
        check(session().draft.severity_level == "Severe", "first draft: Severe (the Severe bumper)",
              session().draft.severity_level)
        if said:
            await text(out, said)
        sent = len(out.markups)
        await text(out, "the rear bumper is not damaged")
        check(session().draft.severity_level == "Severe", "...asked, not answered yet: still Severe",
              session().draft.severity_level)
        asked = questions(out, sent)
        await tap(out, asked[0][2][0] if asked else "")
        check(parts() == ["Boot Lid"] and session().draft.severity_level == want,
              f"...Yes, the Severe bumper off{' (the reporter set ' + repr(said) + ')' if said else ''}: {want}",
              (parts(), session().draft.severity_level))

    print("    (round 4 M1) an Undo raises the overall severity only as far as the part put back needs")
    out = await first_draft(shows=REAR, stubborn=True,
                            sev={"Boot Lid": "Severe", "Rear Bumper": "Moderate", "Parking Sensor": "Minor"})
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged. the boot lid is not damaged")
    asked = questions(out, sent)
    check(session().draft.severity_level == "Severe" and [said for said, _, _ in asked]
          == ["Take Boot Lid off the list?", "Take Rear Bumper off the list?"],
          "first: Severe (the Severe boot lid); both asked about", (session().draft.severity_level, asked))
    edited = len(out.edits)
    await tap(out, asked[1][2][0] if len(asked) == 2 else "")
    check(session().draft.severity_level == "Severe", "...Yes to the Moderate bumper: still Severe (the boot lid)",
          session().draft.severity_level)
    await tap(out, asked[0][2][0] if len(asked) == 2 else "")
    check(parts() == ["Parking Sensor"] and session().draft.severity_level == "Minor",
          "...Yes to the Severe boot lid: Minor (only the sensor left)", (parts(), session().draft.severity_level))
    undo = next((data[0] for said, _, data in edits(out, edited) if said == "Removed: Rear Bumper" and data), "")
    await tap(out, undo)
    check(sorted(parts()) == ["Parking Sensor", "Rear Bumper"] and session().draft.severity_level == "Moderate",
          "...Undo on the bumper: Moderate, not the Severe recorded at its Yes (no Severe part is listed)",
          (parts(), session().draft.severity_level))

    print("    (round 5 M1) a part held off leaves the names and the overall severity of every later redraft")
    sev = {"Rear Bumper": "Severe", "Boot Lid": "Minor", "Parking Sensor": "Minor"}

    def filed_parts() -> tuple:
        data = last_filed() or {}
        return ([item.get("part") for item in data.get("damage_summary") or []], data.get("damaged_parts"),
                data.get("severity_level"))

    for answer in ("Yes", "No, leave it off"):
        out = await first_draft(shows=REAR, stubborn=True, sev=sev)
        sent = len(out.markups)
        await text(out, "the rear bumper is not damaged")
        asked = questions(out, sent)
        await tap(out, asked[0][2][0] if asked else "")
        check(session().draft.severity_level == "Minor", "Yes on the Severe bumper: Minor",
              session().draft.severity_level)
        if answer != "Yes":
            sent = len(out.markups)
            await text(out, "the rear bumper is damaged")
            back = returns(out, sent)
            check(session().draft.severity_level == "Minor" and "Rear Bumper" not in session().draft.damaged_parts
                  and bool(back), "...'the rear bumper is damaged' (the re-read listing it): asked; Minor, not in "
                  "the names", (session().draft.severity_level, session().draft.damaged_parts, back))
            await tap(out, back[0][2][1] if back else "")
        await text(out, "the boot lid is dented")
        check(parts() == ["Boot Lid", "Parking Sensor"] and session().draft.damaged_parts == parts()
              and session().draft.severity_level == "Minor" and "Rear Bumper" not in last_summary(out),
              f"after {answer!r}: 'the boot lid is dented', the re-read listing the Severe bumper again: Minor, the "
              "bumper in neither list nor the summary",
              (parts(), session().draft.damaged_parts, session().draft.severity_level))
        await text(out, "confirm")
        check(filed_parts() == (["Boot Lid", "Parking Sensor"], ["Boot Lid", "Parking Sensor"], "Minor"),
              "...and so it is filed", filed_parts())

    out = await first_draft(shows={1: ["Rear Bumper"]}, stubborn=True, sev=sev)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    await tap(out, asked[0][2][0] if asked else "")
    for words in ("the boot lid is dented", TIME_FIX):
        await text(out, words)
        check(parts() == [] and not session().draft.damaged_parts and "Rear Bumper" not in last_summary(out),
              f"the only part taken off, then {words!r} (the re-read listing it again): not shown again",
              (parts(), session().draft.damaged_parts, last_summary(out)))
    await text(out, "confirm")
    filed = filed_parts()
    check(not filed[0] and not filed[1], "...and not filed", filed)

    out = await first_draft(shows=REAR, stubborn=True, sev=sev)
    await text(out, "Severity: severe")
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    await tap(out, asked[0][2][0] if asked else "")
    await text(out, "the boot lid is dented")
    check(session().draft.severity_level == "Severe" and "Rear Bumper" not in session().draft.damaged_parts,
          "the reporter set Severe: after a Yes and a damage message it stays Severe; the bumper not in the names",
          (session().draft.severity_level, session().draft.damaged_parts))

    print("    (round 6) the overall after a held part: never up with no part left, cut only for a part that set it; "
          "a held part in the names alone")
    out = await first_draft(shows={1: ["Rear Bumper"]}, stubborn=True, sev={"Rear Bumper": "Minor"})
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    await tap(out, asked[0][2][0] if asked else "")
    check(parts() == [] and session().draft.severity_level == "Minor", "the only part, Minor, taken off: Minor",
          (parts(), session().draft.severity_level))
    AI.update(sev={"Rear Bumper": "Severe", "Boot Lid": "Minor"}, level="Severe")
    await text(out, TIME_FIX)
    check(parts() == [] and not session().draft.damaged_parts and session().draft.severity_level == "Minor"
          and "SEVERE" not in last_summary(out), "...a time fix, the re-read listing it again as Severe, overall "
          "Severe: still Minor, no part shown (round 6 L1)", (parts(), session().draft.severity_level))
    AI["shows"] = {1: ["Rear Bumper"], 2: ["Boot Lid"]}
    await text(out, "the boot lid is dented")
    check(parts() == ["Boot Lid"] and session().draft.damaged_parts == ["Boot Lid"]
          and session().draft.severity_level == "Minor",
          "...'the boot lid is dented', the re-read listing the Severe bumper and a Minor boot lid: Minor",
          (parts(), session().draft.damaged_parts, session().draft.severity_level))
    await text(out, "confirm")
    check(filed_parts() == (["Boot Lid"], ["Boot Lid"], "Minor"), "...and so it is filed", filed_parts())

    out = await first_draft(shows={1: ["Bonnet", "Front Bumper"], 2: ["Left Headlamp"], 3: ["Rear Bumper"]},
                            sev={"Bonnet": "Moderate", "Front Bumper": "Moderate", "Left Headlamp": "Moderate",
                                 "Rear Bumper": "Minor"}, level="Severe")
    AI["drop"] = "Rear Bumper"
    await text(out, "the rear bumper is not damaged")
    check("Rear Bumper" not in parts() and session().damage_taken_out == {"Rear Bumper"}
          and session().draft.severity_level == "Severe",
          "the AI's overall Severe above its Moderate parts; words take out the Minor rear bumper (the AI dropping it, "
          "as on WhatsApp): still Severe", (parts(), session().damage_taken_out, session().draft.severity_level))
    AI.update(drop=None, stubborn=True)
    await text(out, TIME_FIX)
    check("Rear Bumper" not in parts() and "Rear Bumper" not in session().draft.damaged_parts
          and session().draft.severity_level == "Severe",
          "...a time fix, the re-read listing the Minor bumper again: still Severe (a lesser part held off doesn't cut "
          "the AI's overall: round 6 L2)", (parts(), session().draft.severity_level))

    out = await first_draft(shows=REAR, stubborn=True, sev=sev)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    asked = questions(out, sent)
    await tap(out, asked[0][2][0] if asked else "")
    AI.update(drop="Rear Bumper", names=["Rear Bumper"], level="Severe")
    await text(out, "the boot lid is dented")
    check(parts() == ["Boot Lid", "Parking Sensor"] and session().draft.damaged_parts == parts()
          and session().draft.severity_level == "Minor" and "Rear Bumper" not in last_summary(out),
          "after a Yes on the Severe bumper, a re-read naming it in damaged_parts only, overall Severe: not in the "
          "names, Minor (round 6 L3)", (parts(), session().draft.damaged_parts, session().draft.severity_level))
    await text(out, "confirm")
    check(filed_parts() == (["Boot Lid", "Parking Sensor"], ["Boot Lid", "Parking Sensor"], "Minor"),
          "...and so it is filed", filed_parts())

    print("    (round 7) a tapped-off part ranks by the higher of the re-read's severity and the one it had at the tap")
    for later, said in (("Minor", "rated lower (Minor)"), ("-", "left unrated")):
        out = await first_draft(shows=REAR, stubborn=True, sev={**sev, "Rear Bumper": "Moderate"})
        sent = len(out.markups)
        await text(out, "the rear bumper is not damaged")
        asked = questions(out, sent)
        await tap(out, asked[0][2][0] if asked else "")
        AI.update(sev={**sev, "Rear Bumper": later}, level="Moderate")
        await text(out, "the boot lid is dented")
        check(parts() == ["Boot Lid", "Parking Sensor"] and "Rear Bumper" not in session().draft.damaged_parts
              and session().draft.severity_level == "Minor",
              f"after a Yes on the Moderate bumper, a re-read listing it {said} with overall Moderate: Minor, "
              "not above every part listed (round 7 L1)",
              (parts(), session().draft.damaged_parts, session().draft.severity_level))


def asked_about(listed: list[str], words: str) -> list[str]:
    """The parts the chat would ask about when the model kept every listed
    one and the words were the reporter's only message since the draft
    (flow._removal_asks)."""
    draft = SecurityIncidentDraft(description="", damage_summary=[DamageSummaryItem(part=p, severity="Moderate")
                                                                  for p in listed], damaged_parts=list(listed))
    return flow._removal_asks(draft, [words], list(listed))


async def check_photos_alone_carry_over() -> None:
    print("26. photos added in review with no words: the draft under review is carried over")
    out = await first_draft(template=NO_SIDE_TEMPLATE, shows=REAR)
    check(parts() == ["Boot Lid", "Rear Bumper", "Parking Sensor"], "first draft: the 3 parts", parts())
    AI.update(drop="Parking Sensor", shows={**REAR, 4: ["Left Tail Lamp"], 5: ["Rear Bumper"]})
    await album(out, 2, "f3a")
    check(READS[-1][0] == 5 and parts() == ["Boot Lid", "Rear Bumper", "Parking Sensor", "Left Tail Lamp"],
          "an album, a fresh read of all 5 photos missing the parking sensor: kept, the new photo's tail lamp added",
          (READS[-1][0], parts()))
    check("New from your photos: Left Tail Lamp" in last_summary(out), "...and the chat names the tail lamp as new",
          last_summary(out))
    check(READS[-1][3] is None and READS[0][3] is None and READS[-1][2] == READS[0][2] == "Hit a pole while parking",
          "...the AI's input as before: no known facts, the same words as the first draft", READS)
    await text(out, "confirm")
    filed = [i.get("part") for i in (last_filed() or {}).get("damage_summary") or []]
    check(filed == ["Boot Lid", "Rear Bumper", "Parking Sensor", "Left Tail Lamp"], "...and that is what is filed",
          filed)

    out = await first_draft(shows={1: ["Front Bumper"], 2: ["Bonnet"], 3: ["Left Wing Mirror"]})
    AI.update(drop="Left Wing Mirror", shows={1: ["Front Bumper"], 2: ["Bonnet"], 3: ["Left Wing Mirror"],
                                              4: ["Left Front Door"]})
    await photo(out)
    check(parts() == ["Front Bumper", "Bonnet", "Left Wing Mirror", "Left Front Door"],
          "one photo on its own: the mirror the re-read missed kept, the door added", parts())
    side = "side of the vehicle the damage is on (stated by the reporter at the car)"
    check(READS[-1][3] == READS[0][3] == {side: "Front"}, "...the AI given only the side, as on the first draft",
          READS[-1][3])
    check(session().draft.severity_level == "Severe", "...the overall severity rises to the Severe door",
          session().draft.severity_level)


# The chat's switches for F4-F6 (14 Dec 2026 real-case test) and M4 (20 Dec
# 2026), each default off: switches() sets the ones given, the others off.
SWITCHES = ("telegram_plate_from_words", "telegram_story_clean", "telegram_keep_unnamed_parts", "telegram_plate_check")


def switches(**on):
    return mock.patch.multiple(flow.settings, **{name: on.get(name, "off") for name in SWITCHES})


# Another vehicle's plate, a question, junk (round 1 H3): with F4 on, each
# leaves the typed plate as it is, as master does.
NOT_OURS = ("the other car's plate is WXY 5678", "third party plate WXY 5678", "the lorry plate was WXY 5678",
            "the courtesy car plate is WXY 5678", "the reg of the other vehicle is WXY 5678",
            "plat kereta pihak ketiga WXY 5678", "nombor plat lori WXY 5678", "is the plate WXY 5678?",
            "should the plate be WXY 5678?", "plate holder broken near the BMW 320 badge", "the car reg 2019 model",
            "the plate is TST 9999 A lorry hit us")
# A plate said, not as a correction of the reporter's own (round 2 H1): with
# F4 on, the typed plate stays too -- F4 takes a plate only from a
# correction or a message that is just a plate; the rest is the AI's.
NOT_A_FIX = ("the Myvi that hit us, plate WXY 5678", "plate WXY 5678 rammed us",
             "the car behind, plate WXY 5678, hit our bumper", "the plate of the car in front was WXY 5678",
             "plat kereta tu WXY 5678", "plate WXY 5678 belongs to the car behind us",
             "my friend's car plate WXY 5678 was parked beside", "check plate WXY 5678",
             "the plate on photo 3 is WXY 5678, ignore that one")


# "Salah" / "wrong" before a plate the reporter denies or warns about:
# never a correction (review of #126 H1). The last may give TST 9999 by
# "the correct one is", or go to the AI; never WXY 5678.
WRONG_BUT_NOT_A_FIX = (
    "wrong plate not WXY 5678", "salah plate bukan WXY 5678", "plate wrong never WXY 5678",
    "plate salah bukan TST9999", "salah plate WXY 5678 tu bukan kereta saya",
    "the wrong plate WXY 5678 is from the workshop", "wrong plate WXY 5678 is in photo 3, ignore",
    "salah plate WXY 5678 dalam gambar 3", "incorrect plate WXY 5678 pls ignore", "salah plate WXY 5678 abaikan",
    "wrong plate WXY 5678 lah, the correct one is TST 9999",
    # Second review of #126: short denials, a photo named.
    "wrong plate isnt WXY 5678", "salah plate tk WXY 5678", "photo 2 wrong plate WXY 5678",
)


async def check_plate_from_words() -> None:
    print("27. (F4) TELEGRAM_PLATE_FROM_WORDS on: a plate the words give is taken from them, even when the read "
          "doesn't pick it out")
    with switches(telegram_plate_from_words="on"):
        await plate_from_words_on()


async def plate_from_words_on() -> None:
    # The real case (staging, 14 Dec): told the typed plate as a known fact,
    # the model kept it for one more redraft after "plate salah, TST 9999".
    for words in ("plate salah, TST 9999", "wrong plate. TST 9999", "sorry wrong plate, TST 9999",
                  "plate number wrong, should be TST 9999", "salah plate, sepatutnya TST 9999",
                  "the plate TST 4321 is wrong, it's TST 9999", "the plate is actually TST 9999",
                  "plate tst9999 not tst 4321", "TST 9999 is the right plate", "my plate is TST 9999",
                  "plat saya TST 9999", "TST 9999", "plate TST 9999 pls", "PLATE SALAH TST9999",
                  "plate salah tst9999", "salah taip plate TST 9999"):
        out = await first_draft(facts=True, deaf_plate=True, shows=REAR)
        await text(out, words)
        check(READS[-1][1].get("vehicle plate") == "TST 4321" and session().ai_draft["vehicle_info"]["plate_number"]
              == "TST 4321", f"{words!r}: the read (told TST 4321) gives TST 4321 back", READS[-1][1])
        check(typed() == ("TST 9999", *TYPED[1:]) and session().vehicle_plate == "TST 9999"
              and "vehicle_plate" in session().typed_pins and "TST 9999" in last_summary(out),
              "...the draft shows TST 9999 at once, the reporter's now (pinned); nothing else changes",
              (typed(), session().typed_pins))
        await text(out, "the boot lid is dented")
        check(typed()[0] == "TST 9999" and READS[-1][1].get("vehicle plate") == "TST 9999",
              "...kept on the next redraft, and that read is told TST 9999", (typed(), READS[-1][1]))
    await text(out, "confirm")
    check(filed_typed()[0] == "TST 9999", "...and it is what is filed", filed_typed())

    for words in ("the other car WXY 1234 hit the boot lid", "WXY 1234 is the courtesy car plate, ours is TST 9999",
                  "the plate is TST 4321 not WXY 1234", "the plate is wrong, see photo 2",
                  "the number plate is cracked too", "plate tst 9999 a", "parked at taman TTD 5", *NOT_OURS,
                  *NOT_A_FIX, "parked at bay 3, plate TST 9999", "plate TST 9999 jalan SS2",
                  "parked at level B2, plate TST 9999", *WRONG_BUT_NOT_A_FIX):
        out = await first_draft(facts=True, deaf_plate=True, shows=REAR)
        await text(out, words)
        check(typed()[0] == "TST 4321" and session().vehicle_plate == "TST 4321"
              and "vehicle_plate" not in session().typed_pins,
              f"{words!r}, the same read: the typed plate stays, nothing pinned (PR #122's, round 1 H3's and "
              "round 2 H1's cases)",
              (typed(), session().typed_pins))
    # A read that takes another vehicle's plate, or a plate asked about, as
    # the car's: the typed plate stays too (master took the read's value).
    for words in (*NOT_OURS[:9], *NOT_A_FIX[:7]):
        out = await first_draft(facts=True, shows=REAR, plate="WXY 5678")
        await text(out, words)
        check(typed()[0] == "TST 4321" and "vehicle_plate" not in session().typed_pins,
              f"{words!r}, the read giving WXY 5678 as the car's: the typed plate stays", typed())
    # The AI's third party's plate is never the car's: said with a plate
    # word, or read as the car's too.
    for plate in (None, "WXY 5678"):
        out = await first_draft(facts=True, deaf_plate=plate is None, plate=plate, third="WXY 5678", shows=REAR)
        await text(out, "the plate WXY 5678")
        check(typed()[0] == "TST 4321" and "vehicle_plate" not in session().typed_pins,
              f"'the plate WXY 5678', the AI's third party's plate (the read giving {plate or 'the typed one'}): "
              "the typed plate stays", typed())
    # The newer message about another car's plate: never its plate.
    out = await first_draft(facts=True, deaf_plate=True, shows=REAR)
    await text(out, "plate salah, TST 9999")
    await text(out, "the other car's plate is WXY 5678")
    check(typed()[0] == "TST 9999", "'plate salah, TST 9999', then (its own redraft) 'the other car's plate is "
          "WXY 5678': TST 9999 stays", typed())
    for deaf in (True, False):
        out = await first_draft(facts=True, deaf_plate=deaf, shows=REAR)
        AI["fail"] = 1
        await text(out, "plate salah, TST 9999")
        await text(out, "the other car's plate is WXY 5678")
        check(typed()[0] == "TST 4321",
              "the same in one redraft (the first's failed), the read giving "
              + ("the typed plate" if deaf else "WXY 5678") + ": never WXY 5678, the typed plate as before", typed())

    # Trial prep M1: a plate alone after words about another vehicle, or
    # in a third party claim, can be the other car's -- the AI's, as on
    # master; a correction still counts.
    for batch in (False, True):
        out = await first_draft(facts=True, deaf_plate=True, shows=REAR)
        if batch:
            AI["fail"] = 1
        await text(out, "a lorry hit our boot lid")
        await text(out, "WXY 5678")
        check(typed()[0] == "TST 4321" and "vehicle_plate" not in session().typed_pins,
              "'a lorry hit our boot lid', then 'WXY 5678' (" + ("one redraft" if batch else "two redrafts")
              + "): the typed plate stays, nothing pinned (trial prep M1)", (typed(), session().typed_pins))
    third_claim = TEMPLATE_REPLY.replace("): Own damage", "): Third party")
    for words, want in (("WXY 5678", "TST 4321"), ("plate WXY 5678 pls", "TST 4321"),
                        ("plate salah, TST 9999", "TST 9999")):
        out = await first_draft(facts=True, deaf_plate=True, shows=REAR, template=third_claim)
        await text(out, words)
        check(typed()[0] == want, f"a third party claim, {words!r}: {want} (trial prep M1)", typed())

    # Two plate messages in one redraft (the first's failed): the newest
    # wins, though the read took the older one's plate.
    out = await first_draft(facts=True, shows=REAR)
    AI.update(fail=1, plate="TST 8888")
    await text(out, "the plate is TST 8888")
    await text(out, "sorry, plate TST 9999")
    check(typed()[0] == "TST 9999" and session().vehicle_plate == "TST 9999",
          "'the plate is TST 8888' (its redraft failed), then 'sorry, plate TST 9999', the read giving TST 8888: "
          "TST 9999", (typed(), session().vehicle_plate))
    # The read's own value stands when the words give it (its form kept).
    out = await first_draft(facts=True, shows=REAR, plate="TST9999")
    await text(out, "plate salah, TST 9999")
    check(typed()[0] == "TST9999", "the read giving 'TST9999', which the words give: the read's value, as before",
          typed())

    plates, latest = flow._plates_in_words, flow._plate_from_words
    for words, want in (
        ("plate salah, TST 9999", ["TST 9999"]),
        ("plate tst9999", ["TST 9999"]),
        ("the plate is SAB 1234 A", ["SAB 1234 A"]),
        ("the plate is SAB 1234 A.", ["SAB 1234 A"]),
        ("plate SAB 1234 A is ours", ["SAB 1234 A"]),
        ("the plate is TST 9999 I think", ["TST 9999"]),
        ("plate tst 9999 a", [None]),
        ("plate TST 9999 A pole was hit", ["TST 9999"]),
        ("plate tst 9999 a lorry hit us", ["TST 9999"]),
        ("the other car WXY 1234 hit the boot lid", []),
        ("WXY 1234 is the courtesy car plate, ours is TST 4321", ["WXY 1234", "TST 4321"]),
        ("the plate TST 4321 is wrong, it's TST 9999", ["TST 9999"]),
        ("plate TST 9999 at taman TTD 5", ["TST 9999"]),
        ("lot 5, unit 4, car 2, plate TST 9999", ["TST 9999"]),
        ("plate TST 9999, yes TST 9999", ["TST 9999"]),
        ("plate is WXY 1234, photo P05 at 5pm", ["WXY 1234"]),
        ("is the plate WXY 5678?", []),
        ("should the plate be WXY 5678", []),
        ("plate TST 9999 ke", []),
        ("plate holder broken near the BMW 320 badge", []),
        ("the car reg 2019 model", []),
        ("the plate lamp near TST 9999 is out", []),
    ):
        check(plates(words) == want, f"{words!r} gives {want}", plates(words))
    check(plates("plate WXY 5678", {"wxy5678"}) == [] and latest(["plate WXY 5678"], None, {"wxy5678"}) is None,
          "'plate WXY 5678', the AI's third party's: no plate", plates("plate WXY 5678", {"wxy5678"}))
    for messages, ai_value, want in (
        (["plate salah, TST 9999"], "TST 4321", "TST 9999"),
        (["plate salah, TST 9999"], "TST 9999", None),
        (["plate salah, TST 9999"], None, "TST 9999"),
        (["the plate is TST 8888", "sorry, plate TST 9999"], "TST 8888", "TST 9999"),
        (["sorry, plate TST 9999", "the boot lid is dented"], "TST 4321", "TST 9999"),
        (["plate TST 9999", "WXY 1234 is the courtesy car plate, ours is TST 4321"], None, None),
        (["the plate is wrong, see photo 2"], "WXY 1234", None),
        (["the boot lid is dented"], "WXY 1234", None),
        *(([words], None, None) for words in NOT_OURS),
        (["plate salah, TST 9999", "the other car's plate is WXY 5678"], None, None),
        (["plate salah, TST 9999", "a lorry hit the boot lid"], None, "TST 9999"),
        # Round 2 H1: only a correction of the reporter's own plate, or a
        # message that is just a plate.
        *(([words], None, None) for words in NOT_A_FIX),
        (["parked at bay 3, plate TST 9999"], None, None),
        (["the date is wrong, plate TST 9999"], None, None),
        (["plate salah, TST 9999", "check plate WXY 5678"], None, None),
        (["plate salah, TST 9999", "my Honda HRV 2019 has a dent"], None, "TST 9999"),
        (["TST 9999"], None, "TST 9999"),
        (["plate TST 9999 pls"], None, "TST 9999"),
        (["sorry, plate TST 9999"], None, "TST 9999"),
        (["my plate is TST 9999"], None, "TST 9999"),
        (["TST 9999 is my plate"], None, "TST 9999"),
        (["ours is plate TST 9999"], None, "TST 9999"),
        (["plat saya TST 9999"], None, "TST 9999"),
        (["nombor plat kereta saya TST 9999"], None, "TST 9999"),
        (["the correct plate is TST 9999"], None, "TST 9999"),
        (["plate TST 9999, that one is wrong"], None, None),
        (["plate tst9999 not tst 4321"], None, None),
    ):
        check(latest(messages, ai_value) == want, f"{messages!r}, the read giving {ai_value}: {want}",
              latest(messages, ai_value))
    bare_ok = flow._bare_plate_ok
    check(bare_ok(["the boot lid is dented", "Hit a pole while parking"], "Own damage")
          and bare_ok(["the boot lid is dented"], None)
          and not bare_ok(["a lorry hit our boot lid"], "Own damage")
          and not bare_ok(["the boot lid is dented"], "Third party")
          and not bare_ok(["the boot lid is dented"], "TP")
          and latest(["WXY 5678"], None, set(), set(), bare=False) is None
          and latest(["plate WXY 5678 pls"], None, set(), set(), bare=False) is None
          and latest(["plate salah, TST 9999"], None, set(), set(), bare=False) == "TST 9999"
          and latest(["plate salah, TST 9999", "WXY 5678"], None, set(), set(), bare=False) is None,
          "a plate alone is taken only with no other vehicle in the words and no third party claim; a "
          "correction still is (trial prep M1)")
    for messages, own_keys, want in (
        *(([words], {"tst4321"}, None) for words in WRONG_BUT_NOT_A_FIX),
        (["salah plate WXY 5678, tu bukan kereta saya"], {"tst4321"}, None),
        (["plate salah TST9999 pls"], {"tst4321"}, "TST 9999"),
        # Place codes, as before (review of #126 H1).
        (["salah lot B12"], {"tst4321"}, None),
        (["plate salah jalan SS2"], {"tst4321"}, None),
        (["wrong level B2 plate TST 9999"], {"tst4321"}, "TST 9999"),
        (["PLATE SALAH TST9999"], {"tst4321"}, "TST 9999"),
        (["plate salah tst9999"], {"tst4321"}, "TST 9999"),
        (["salah taip plate TST 9999"], {"tst4321"}, "TST 9999"),
        (["plate wrong TST9999"], {"tst4321"}, "TST 9999"),
        (["plate salah TST 4321"], {"tst4321"}, None),
        (["plate is not TST 9999"], {"tst4321"}, None),
        (["plate TST 4321 salah TST 9999"], {"tst4321"}, "TST 9999"),
    ):
        check(latest(messages, None, set(), own_keys) == want,
              f"{messages!r}, the typed plate TST 4321: {want} (trial prep L1, review of #126 H1)",
              latest(messages, None, set(), own_keys))
    check(latest(["plate tst9999 not tst 4321"], None, set(), {"tst4321"}) == "TST 9999"
          and latest(["plate tst9999 not tst 1111"], None, set(), {"tst4321"}) is None,
          "'plate tst9999 not tst 4321' with TST 4321 the reporter's own (typed): TST 9999; denying another "
          "plate: none", latest(["plate tst9999 not tst 4321"], None, set(), {"tst4321"}))
    others = flow._said_as_others
    for messages, want in ((["the other car's plate is WXY 5678"], True), (["is the plate WXY 5678?"], True),
                           (["plate WXY 5678"], False), (["the boot lid is dented"], False),
                           (["is the plate WXY 5678?", "yes the plate is WXY 5678"], False)):
        check(others(messages, "WXY 5678") == want, f"{messages!r}: WXY 5678 only another's or asked -- {want}",
              others(messages, "WXY 5678"))


VIN_MADE_UP = "JT1BR32E7W0123456"
STORY = (f"The insured vehicle WXY 1234 (VIN: {VIN_MADE_UP}) reversed into a pole at the carpark. "
         "The reporter typed the plate as TST 4321, but the plate appears to have been misreported. "
         "The boot lid and rear bumper are dented.")
CLEAN_STORY = "The insured vehicle TST 4321 reversed into a pole at the carpark. The boot lid and rear bumper are dented."


async def check_story_cleaned() -> None:
    print("28. (F5) TELEGRAM_STORY_CLEAN on: the story names the reporter's plate, not one known to be the car's "
          "under another value, and no VIN")
    with switches(telegram_plate_from_words="on", telegram_story_clean="on"):
        await story_cleaned_on()


async def story_cleaned_on() -> None:
    out = await first_draft(facts=True, plate="WXY 1234", story=STORY, shows=REAR)
    check(session().draft.description == CLEAN_STORY,
          "a story naming the plate read off the photos, a VIN, and calling the typed plate misreported: the "
          "typed plate in its place, no VIN, no such sentence", session().draft.description)
    check(CLEAN_STORY in last_summary(out) and "WXY 1234" not in last_summary(out)
          and VIN_MADE_UP not in last_summary(out) and "misreported" not in last_summary(out),
          "...the chat's 'What Happened' is the cleaned story", last_summary(out))
    check(session().ai_draft["description"] == STORY, "...the AI's own reading is kept as it said it (ai_draft)",
          session().ai_draft["description"])
    await text(out, "confirm")
    check((last_filed() or {}).get("description") == CLEAN_STORY, "...and the cleaned story is what is filed",
          (last_filed() or {}).get("description"))

    # The photo's plate is remembered: a later read told the typed plate
    # still writing the photo's into its story.
    out = await first_draft(facts=True, plate="WXY 1234", story="The insured vehicle WXY 1234 hit a pole.",
                            shows=REAR)
    AI["plate"] = "TST 4321"
    await text(out, "the boot lid is dented")
    check(session().draft.description == "The insured vehicle TST 4321 hit a pole."
          and session().read_plates == {"WXY 1234", "TST 4321"},
          "a later read giving the typed plate, its story still the photo's: the typed plate (the read is "
          "remembered)", (session().draft.description, session().read_plates))

    out = await first_draft(facts=True, deaf_plate=True, shows=REAR,
                            story="The insured vehicle TST 4321 reversed into a pole. The boot lid is dented.")
    await text(out, "plate salah, TST 9999")
    check(session().draft.description == "The insured vehicle TST 9999 reversed into a pole. The boot lid is dented.",
          "'plate salah, TST 9999', a story still naming TST 4321: it names TST 9999", session().draft.description)
    # The old plate in the reporter's own story ("What happened: TST 4321
    # ..."): the plate their words replaced is never the car's again.
    out = await first_draft(facts=True, deaf_plate=True, shows=REAR,
                            template=TEMPLATE_REPLY.replace("What happened: Hit", "What happened: TST 4321 hit"),
                            story="The insured vehicle TST 4321 reversed into a pole.")
    check(session().draft.description == "The insured vehicle TST 4321 reversed into a pole.",
          "the typed plate in the reporter's own story: the story stands", session().draft.description)
    await text(out, "plate salah, TST 9999")
    await text(out, "the boot lid is dented")
    check(session().draft.description == "The insured vehicle TST 9999 reversed into a pole."
          and session().replaced_plates == {"TST 4321"},
          "...'plate salah, TST 9999', then a damage message: still TST 9999 (the replaced plate is remembered)",
          (session().draft.description, session().replaced_plates))

    # Round 2 H2: the AI's story setting the photo's plate against the
    # typed one -- the sentence goes, never turned against the reporter.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR,
                            story="The insured vehicle WXY 1234 reversed into a pole. The plate in the photos (WXY "
                                  "1234) does not match the plate provided by the reporter. The boot lid is dented.")
    check(session().draft.description == "The insured vehicle TST 4321 reversed into a pole. The boot lid is dented.",
          "a story saying the photo's plate doesn't match the typed one: that sentence goes, not rewritten",
          session().draft.description)

    keep = "The insured vehicle was hit by a third party lorry WXY 5678 while parked. The boot lid is dented."
    out = await first_draft(facts=True, third="WXY 5678", story=keep, shows=REAR)
    check(session().draft.description == keep, "a third party's plate (the AI read it as theirs): kept",
          session().draft.description)
    for story in ("The insured vehicle collided with WXY 5678 at the junction.",
                  "The insured vehicle was rear-ended by a Lexus RX 350.", "Car WXY 5678 hit the insured vehicle.",
                  "The insured vehicle was parked beside WXY 5678.", "Kereta dilanggar oleh lori WXY 5678."):
        out = await first_draft(facts=True, plate="ABC 1234", story=story, shows=REAR)
        check(session().draft.description == story, f"{story!r} (the photo's plate ABC 1234): as written",
              session().draft.description)
    other = "The other car WXY 1234 hit the boot lid of the insured vehicle."
    out = await first_draft(facts=True, story=other, shows=REAR)
    AI["plate"] = "WXY 1234"
    await text(out, "the other car WXY 1234 hit the boot lid")
    check(typed()[0] == "TST 4321" and session().draft.description == other,
          "'the other car WXY 1234 hit the boot lid', the read taking it as the plate: the story keeps it",
          (typed(), session().draft.description))
    out = await first_draft(facts=True, plate="WXY 1234", template=TEMPLATE_REPLY.replace("Vehicle Plate: TST 4321\n", ""),
                            story=f"The insured vehicle WXY 1234 (VIN: {VIN_MADE_UP}) reversed into a pole.",
                            shows=REAR)
    check(typed()[0] == "WXY 1234" and session().draft.description == "The insured vehicle WXY 1234 reversed into a pole.",
          "no plate typed: the plate the AI read is the draft's, its story's plates stand (its VIN goes)",
          session().draft.description)
    # Round 1 M1: the typed plate was the third party's; the reporter's
    # words give theirs. The third party's sentence is never touched.
    tp = "The insured vehicle was hit by a third party car TST 4321. The boot lid is dented."
    out = await first_draft(facts=True, deaf_plate=True, third="TST 4321", story=tp, shows=REAR)
    await text(out, "ours is plate TST 9999")
    check(typed()[0] == "TST 9999" and session().draft.description == tp,
          "the typed TST 4321 the third party's, 'ours is plate TST 9999': TST 9999, the story as written",
          (typed(), session().draft.description))
    await text(out, "the boot lid is dented")
    check(session().draft.description == tp and session().draft.third_party_info.plate_number == "TST 4321",
          "...and on the next redraft: the story's third party car still TST 4321, as its field",
          session().draft.description)

    clean = flow._clean_story
    ours = {"abc1234"}
    for story, plate, want in (
        # Round 1 H1: only plates known to be this car's are rewritten.
        ("The insured vehicle collided with WXY 5678.", "TST 1214", None),
        ("The insured vehicle was rear-ended by a Lexus RX 350.", "TST 1214", None),
        ("The insured Mercedes GLC 300 was hit by a Nissan NV200.", "TST 1214", None),
        ("A motorcyclist WXY 5678 hit the left mirror.", "TST 1214", None),
        ("Car WXY 5678 hit the insured vehicle.", "TST 1214", None),
        ("The insured vehicle was parked beside WXY 5678.", "TST 1214", None),
        ("Kereta dilanggar oleh lori WXY 5678.", "TST 1214", None),
        ("Kereta pihak ketiga WXY 5678 melanggar bonet.", "TST 1214", None),
        ("The vehicle was hit by WXY 5678 while parked.", None, None),
        ("The insured Mazda CX5 hit a pole; the Toyota RAV4 behind it was not hit.", "TST 1214", None),
        ("Nothing about plates here: Lexus RX 350 parked at SS15 near PJU 7, bay 3, level B2, jalan SS2/24, P12.",
         "TST 1214", None),
        ("The vehicle TST 1214 was hit by a car travelling in the wrong direction.", "TST 1214", None),
        ("The insured vehicle ABC 1234 reversed into a pole.", "TST 1214",
         "The insured vehicle TST 1214 reversed into a pole."),
        ("The insured vehicle, registration ABC1234, reversed into a pole.", "TST 1214",
         "The insured vehicle, registration TST 1214, reversed into a pole."),
        # Round 2 M1: only where it stands for the insured car -- "the
        # insured vehicle ABC 1234" even beside a lorry (the commonest case).
        ("Kereta ABC 1234 terundur ke tiang.", "TST 1214", None),
        ("Kenderaan yang diinsuranskan ABC 1234 terundur ke tiang.", "TST 1214",
         "Kenderaan yang diinsuranskan TST 1214 terundur ke tiang."),
        ("The insured vehicle ABC 1234 was hit by a lorry.", "TST 1214",
         "The insured vehicle TST 1214 was hit by a lorry."),
        ("The insured vehicle ABC 1234 was rear-ended by a lorry.", "TST 1214",
         "The insured vehicle TST 1214 was rear-ended by a lorry."),
        # Trial prep M2: a plain "the vehicle" can be another's.
        ("The vehicle (ABC 1234) reversed into a pole.", "TST 1214", None),
        ("The vehicle (ABC 1234) that rear-ended the insured car fled the scene.", "TST 1214", None),
        ("The car, ABC 1234, hit the insured vehicle.", "TST 1214", None),
        ("Kereta yang diinsuranskan ABC 1234 terundur ke tiang.", "TST 1214",
         "Kereta yang diinsuranskan TST 1214 terundur ke tiang."),
        ("The insured vehicle's rear plate ABC 1234 is bent.", "TST 1214",
         "The insured vehicle's rear plate TST 1214 is bent."),
        ("The reporter's car, plate ABC 1234, was hit.", "TST 1214", "The reporter's car, plate TST 1214, was hit."),
        ("A white Myvi ABC 1234 then hit the insured vehicle.", "TST 1214", None),
        ("Their car ABC 1234 hit the insured vehicle.", "TST 1214", None),
        ("The vehicle ABC 1234 reversed into a pole.", "TST 1214", None),
        ("The lorry, plate ABC 1234, hit the insured vehicle.", "TST 1214", None),
        ("Kenderaan ABC 1234 dilanggar oleh lori.", "TST 1214", None),
        ("The insured vehicle ABC 1234 reversed into a pole.", None, None),
        # Round 1 H2: never the accident's story, only the plate clause.
        ("Vehicle TST 1214, shown as ABC 1234 in photo P02, was rear-ended by a lorry and the boot lid is dented.",
         "TST 1214", "Vehicle TST 1214 was rear-ended by a lorry and the boot lid is dented."),
        ("Vehicle TST 1214 (shown as ABC 1234 in photo P02) was rear-ended by a lorry and the boot lid is dented.",
         "TST 1214", "Vehicle TST 1214 was rear-ended by a lorry and the boot lid is dented."),
        ("The licence plate is bent and the bumper is incorrectly aligned.", "TST 1214", None),
        ("The rear plate TST 1214 is bent and the bumper shows a different paint shade.", "TST 1214", None),
        ("The damage to vehicle plate TST 1214 is inconsistent with a low-speed reversing impact.", "TST 1214", None),
        ("The registration number provided by the reporter appears incorrect.", "TST 1214", None),
        ("The registration number provided by the reporter appears incorrect. The boot lid is dented.", "TST 1214",
         "The boot lid is dented."),
        ("The plate was given as TST 1214, but the photos show ABC 1234. The boot lid is dented.", "TST 1214",
         "The boot lid is dented."),
        ("The plate TST 1214 was mistyped, and the boot lid is dented.", "TST 1214", "The boot lid is dented."),
        ("The third party's plate was misreported. The boot lid is dented.", "TST 1214", None),
        ("The reporter stated the rear number plate is not damaged; this differs from photo P03.", "TST 1214", None),
        ("The plate is TST 1214. The rear number plate holder is cracked.", "TST 1214", None),
        # Round 1 L1/L2: a VIN by its label or its shape, as a phrase; a
        # sentence's "A" is no plate's letter.
        ("The VIN PM2L251S1AB234567 was visible.", "TST 1214", "The VIN was visible."),
        ("Job ref JOB2026121600001X opened.", "TST 1214", None),
        (f"The vehicle (chassis no. {VIN_MADE_UP}) was hit.", "TST 1214", "The vehicle was hit."),
        (f"The car, VIN {VIN_MADE_UP}, was hit.", None, "The car was hit."),
        (f"VIN: {VIN_MADE_UP}. The boot lid is dented.", "TST 1214", "The boot lid is dented."),
        ("TST 1214 A pole was hit.", "TST 1214", None),
        ("The insured vehicle ABC 1234 A pole was hit.", "TST 1214", "The insured vehicle TST 1214 A pole was hit."),
        # Round 2 H2: plates set against each other -- the sentence goes
        # when it holds no fact, never rewritten (alone: never emptied).
        ("Plate ABC 1234 is not correct.", "TST 1214", None),
        ("The plate in the photos (ABC 1234) does not match the plate provided by the reporter.", "TST 1214", None),
        ("The number plate visible in the photos reads ABC 1234 instead.", "TST 1214", None),
        ("The boot lid is dented. Plate ABC 1234 is not correct.", "TST 1214", "The boot lid is dented."),
        ("The boot lid is dented. The plate in the photos (ABC 1234) does not match the plate provided by the "
         "reporter.", "TST 1214", "The boot lid is dented."),
        ("The boot lid is dented. The number plate visible in the photos reads ABC 1234 instead.", "TST 1214",
         "The boot lid is dented."),
        ("The boot lid is dented. Plat ABC 1234 tidak sama dengan plat yang diberi.", "TST 1214",
         "The boot lid is dented."),
        ("The boot lid is dented. The photos show ABC 1234 while the reporter provided TST 1214.", "TST 1214",
         "The boot lid is dented."),
        ("The insured vehicle reversed into a pole, and its plate reads ABC 1234 instead.", "TST 1214",
         "The insured vehicle reversed into a pole."),
        ("The plate reads ABC 1234 instead after the impact.", "TST 1214", None),
        ("The insured vehicle ABC 1234 does not match the typed plate after the impact.", "TST 1214", None),
        ("The insured vehicle ABC 1234 reversed into a pole instead of braking.", "TST 1214",
         "The insured vehicle TST 1214 reversed into a pole instead of braking."),
        # Round 2 M2: no broken fragment, a list's "plate" kept, the space
        # between sentences kept.
        ("The boot lid is dented. However, the photos show the plate as ABC 1234, which differs from the typed "
         "TST 1214.", "TST 1214", "The boot lid is dented."),
        ("The plate number provided by the reporter, recorded as TST 1214, appears to be incorrect as the photos "
         "show ABC 1234. The boot lid is dented.", "TST 1214", "The boot lid is dented."),
        ("The plate was given as TST 1214, but the photos show ABC 1234, and the vehicle sustained damage to the "
         "boot lid, plate, tail lamp and bumper.", "TST 1214",
         "The vehicle sustained damage to the boot lid, plate, tail lamp and bumper."),
        ("The boot lid is dented. Although the reporter typed TST 1214, the photos show ABC 1234, which is "
         "clearly visible on the rear bumper.", "TST 1214", "The boot lid is dented."),
        ("Although the reporter typed TST 1214, the photos show ABC 1234, which is dented on the rear bumper.",
         "TST 1214", None),
        ("The bumper is scratched. The plate TST 1214 was mistyped, and the boot lid is dented.", "TST 1214",
         "The bumper is scratched. The boot lid is dented."),
        # Round 2 L1: a bare 17-character code is a VIN only in a sentence
        # about a VIN or chassis.
        ("Policy V0123456789ABCDEF covers it.", "TST 1214", None),
        ("Part number 52119BZ23000A1B2C is needed.", "TST 1214", None),
        ("The chassis stamp reads JT1BR32E7W0123456 clearly.", "TST 1214", "The chassis stamp reads clearly."),
        # Trial prep L1: "conflicts with"; a first clause left alone; a VIN
        # in brackets with more in them.
        ("The boot lid is dented. Plate ABC 1234 conflicts with the plate typed.", "TST 1214",
         "The boot lid is dented."),
        ("The boot lid is dented. The plate, given as TST 1214, conflicts with the photos showing ABC 1234.",
         "TST 1214", "The boot lid is dented."),
        ("The boot lid is dented. The plate, given as TST 1214, is shown in the photos as ABC 1234.", "TST 1214",
         "The boot lid is dented."),
        ("The plate, given as TST 1214, is shown in the photos as ABC 1234.", "TST 1214", None),
        (f"The insured vehicle (chassis no. {VIN_MADE_UP}, plate ABC 1234) was hit.", "TST 1214",
         "The insured vehicle (plate TST 1214) was hit."),
        (f"The insured vehicle (TST 1214, VIN {VIN_MADE_UP}) was hit.", "TST 1214",
         "The insured vehicle (TST 1214) was hit."),
        (f"The insured vehicle (plate TST 1214, chassis {VIN_MADE_UP}) was hit.", "TST 1214",
         "The insured vehicle (plate TST 1214) was hit."),
    ):
        got = clean(story, plate, not_ours=ours)
        check(got == (story if want is None else want),
              f"{story!r} ({plate or 'no plate of the reporter'}) -> {'as written' if want is None else want!r}", got)
    for story in ("The registration number provided by the reporter appears incorrect.", f"VIN: {VIN_MADE_UP}.",
                  "The plate was given as TST 1214, but the photos show ABC 1234.", "Plate ABC 1234 is not correct.",
                  "However, the photos show the plate as ABC 1234, which differs from the typed TST 1214."):
        check(bool((clean(story, "TST 1214", not_ours=ours) or "").strip()), f"{story!r}: never emptied",
              clean(story, "TST 1214", not_ours=ours))

    # Trial 20 Dec 2026: the AI's stories named the insured car by its make
    # and model, the plate it read off the photos right after it, and the
    # other car in the same clause ("struck from behind by another
    # vehicle") -- 5 stories of 5 kept the plate read. Made-up plates only.
    car = ("Honda", "Vezel", "White")
    read = {flow._plate_key("ABC7530X")}
    both = read | {"abc1234"}
    trial = (
        "The white Honda Vezel bearing registration number ABC 7530 X sustained rear-end collision damage when it was "
        "struck from behind by another vehicle while stationary at a traffic light.",
        "Official loss assessment report for a rear-end collision involving a white Honda Vezel bearing plate number "
        "ABC 7530 X. The incident occurred while the vehicle was stationary at a traffic light.",
        "On the reported date, the insured white Honda Vezel bearing registration number ABC 7530 X was stationary at "
        "a traffic light when it was struck from behind by another vehicle.",
        "Official loss assessment report for a rear-end collision occurring on 19/12/2026 at 18:10. The insured Honda "
        "Vezel (Plate: ABC 7530 X) was struck from behind by another vehicle while stationary at a traffic light.",
    )
    for story in (*trial,
                  # The same, written other ways.
                  "The insured Honda HR-V bearing reg. no. ABC 7530 X was struck from behind by another vehicle.",
                  "The white Honda Vezel ABC7530X was struck from behind by another vehicle.",
                  "The insured vehicle, a white Honda Vezel bearing registration number ABC 7530 X, was struck from "
                  "behind by another vehicle.",
                  "The white Honda Vezel (ABC 7530 X), the insured vehicle, was struck from behind by another vehicle.",
                  "The pearl white Honda Vezel, registration ABC 7530 X, was rear-ended by a lorry.",
                  "The insured's Honda Vezel with plate number ABC 7530 X was rear-ended by a lorry.",
                  "Kereta Honda Vezel yang diinsuranskan ABC 7530 X telah dilanggar dari belakang oleh kenderaan lain.",
                  # Ours rewritten, the other car's beside it kept.
                  "The insured Honda Vezel ABC 7530 X was struck from behind by another vehicle bearing registration "
                  "number ABC 1234."):
        want = re.sub(r"ABC ?7530 ?X", "TST 1221", story)
        got = clean(story, "TST 1221", not_ours=both, car=car)
        check(got == want, f"(trial 20 Dec 2026) {story!r}: the plate read becomes the reporter's TST 1221, the rest "
              "as written", got)
    for story, why in (
            ("The insured Honda Vezel was struck from behind by another vehicle bearing registration number ABC 1234.",
             "another vehicle's plate"),
            ("The insured Honda Vezel was hit by the third party's Honda Vezel (ABC 1234).",
             "the third party's car, of the same make and model"),
            ("The insured Honda Vezel was hit by the other car (ABC 1234).", "the other car's"),
            ("TP vehicle ABC 1234 hit the insured Honda Vezel.", "the TP vehicle's"),
            ("The insured vehicle was struck from behind by a white Honda Vezel ABC 1234.",
             "a car of the same make and model after 'by'"),
            ("A Myvi and a white Honda Vezel ABC 1234 collided at the junction.", "after 'and': either car"),
            ("A white Honda Vezel ABC 1234 then hit the insured vehicle.", "the insured car named apart from it"),
            ("The black Honda Vezel ABC 1234 was struck from behind.", "another colour than the draft's white"),
            ("The vehicle ABC 1234 was struck from behind by another vehicle.", "a plain 'the vehicle' (trial prep M2)"),
            ("The non-insured Honda Vezel ABC 1234 was struck from behind.", "'non-insured'"),
            ("The third party owner's Honda Vezel ABC 1234 hit the insured vehicle.", "an owner's, not the insured's"),
            # Plates set against each other: never rewritten.
            ("The white Honda Vezel bearing registration number ABC 1234 does not match the plate provided.",
             "a plate set against the given one, alone (never emptied)"),
            ("The white Honda Vezel bearing registration number ABC 1234, while the reporter typed TST 1221, was "
             "struck from behind by another vehicle.", "set against the reporter's in another clause, with a fact")):
        got = clean(story, "TST 1221", not_ours=both, car=car)
        check(got == story, f"(trial 20 Dec 2026) {story!r}: as written -- {why}", got)
    got = clean(trial[0] + " The plate in the photos (ABC 7530 X) does not match the plate provided by the reporter.",
                "TST 1221", not_ours=read, car=car)
    check(got == re.sub(r"ABC 7530 X", "TST 1221", trial[0]),
          "...a sentence setting the plates against each other still goes, as before", got)
    check(all(clean(story, "TST 1221", not_ours={"abc1234"}, car=car) == story for story in trial)
          and all(clean(story, None, not_ours=read, car=car) == story for story in trial),
          "...a plate not known to be the car's, or no plate of the reporter's: the trial's stories as written",
          [clean(story, "TST 1221", not_ours={"abc1234"}, car=car) for story in trial])
    check([clean(story, "TST 1221", not_ours=read) == story for story in trial] == [True, True, False, False],
          "...without the draft's make and model: 'the (white) Honda Vezel ...' as written, 'the insured (white) "
          "Honda Vezel ...' still the reporter's plate", [clean(story, "TST 1221", not_ours=read) for story in trial])
    out = await first_draft(facts=True, plate="ABC 7530 X", story=trial[0], shows=REAR,
                            car={"make": "Honda", "model": "Vezel", "body_type": "SUV", "color": "White"})
    check(session().draft.description == re.sub(r"ABC 7530 X", "TST 4321", trial[0])
          and "7530" not in last_summary(out) and session().ai_draft["description"] == trial[0],
          "a chat draft, the AI reading ABC 7530 X off the photos and writing the trial's story: the typed TST 4321 in "
          "its place (the draft's make, model and colour passed on)", session().draft.description)
    await text(out, "confirm")
    check((last_filed() or {}).get("description") == re.sub(r"ABC 7530 X", "TST 4321", trial[0]),
          "...and that is what is filed", (last_filed() or {}).get("description"))

    # Review of #129, round 1 (made-up plates: ABC 1234 another car's, ABC
    # 7530 X the plate read). H1: a car named by the draft's make (and
    # model) is ours only when nothing before it says it is another's and
    # what follows says it is the one hit -- the reporter's plate never goes
    # on another car, for a draft with no colour or with the make only
    # too. H2: a sentence that already names the reporter's plate is never
    # rewritten: it sets the plates side by side. M1: a ";" or "," in
    # brackets never splits a sentence.
    other_car = (
        "The other vehicle, a white Honda Vezel (ABC 1234), fled the scene.",
        "The other vehicle, a white Honda Vezel bearing registration number ABC 1234, fled the scene.",
        "The third-party vehicle was a white Honda Vezel bearing registration number ABC 1234.",
        "The third party vehicle is a white Honda Vezel bearing registration number ABC 1234.",
        "The third party, driving a white Honda Vezel bearing registration number ABC 1234, failed to stop in time.",
        "The insured vehicle was rear-ended by the driver of a white Honda Vezel bearing registration ABC 1234.",
        "The vehicle was rear-ended by the driver of a white Honda Vezel bearing registration ABC 1234.",
        "While stationary at a traffic light, the vehicle was struck from behind by the driver of a white Honda "
        "Vezel bearing registration number ABC 1234.",
        "The offending vehicle, a white Honda Vezel bearing registration number ABC 1234, struck the rear of our "
        "client's car.",
        "The vehicle behind, a white Honda Vezel bearing registration number ABC 1234, failed to brake.",
        "The vehicle that caused the collision was a white Honda Vezel bearing registration number ABC 1234.",
        "The culprit was a white Honda Vezel bearing registration number ABC 1234.",
        "Another vehicle, a white Honda Vezel bearing registration number ABC 1234, collided with the rear of the "
        "car.",
        "A second white Honda Vezel bearing registration number ABC 1234 then collided with the rear.",
        "Behind it, a white Honda Vezel bearing plate number ABC 1234 failed to stop.",
        "It was struck from behind; the white Honda Vezel bearing registration number ABC 1234 then fled.",
        "It was hit from the rear. The white Honda Vezel bearing registration number ABC 1234 that hit it fled.",
        "The driver of a white Honda Vezel bearing registration number ABC 1234 rear-ended the stationary vehicle.",
        "A white Honda Vezel (ABC 1234) driven by the third party rear-ended the vehicle.",
        "A white Honda Vezel bearing registration number ABC 1234, driven by the third party, rear-ended the "
        "vehicle.",
        "CCTV shows a white Honda Vezel bearing registration number ABC 1234 approaching from behind.",
        "The third party's vehicle, a white Honda Vezel (ABC 1234), rear-ended the car.",
        "The TP vehicle, a white Honda Vezel (ABC 1234), rear-ended the car.",
        "The third party's white Honda Vezel ABC 1234 rear-ended the car.",
        "Pihak ketiga memandu sebuah Honda Vezel putih bernombor ABC 1234.",
        "Kenderaan pihak ketiga, sebuah Honda Vezel putih dengan nombor pendaftaran ABC 1234, melanggar bahagian "
        "belakang.",
        "The insured vehicle was struck from behind, after which a white Honda Vezel bearing registration number "
        "ABC 1234 drove off.",
        "The insured vehicle was stationary; a white Honda Vezel bearing registration number ABC 1234 then "
        "rear-ended it.",
        "The insured vehicle was stationary. A white Honda Vezel bearing registration number ABC 1234 then "
        "rear-ended it.",
        "A white Honda Vezel bearing registration number ABC 1234 rear-ended it while it waited at the light.",
        "Both vehicles were Honda Vezels; the one bearing registration number ABC 1234 was at fault.",
        "Both vehicles were white Honda Vezels. The Honda Vezel bearing registration number ABC 1234 was at fault.",
        "The insured Honda Vezel (TST 1221) was hit by a white Honda Vezel. The Honda Vezel ABC 1234 was driven by "
        "the third party.",
        "The collision involved two white Honda Vezels, the insured unit and the Honda Vezel ABC 1234.",
        "The rear-ending Honda Vezel ABC 1234 sustained front damage.",
        "Witnesses identified the other driver's Honda Vezel as a white Honda Vezel bearing registration number ABC "
        "1234.",
        "The other driver, in a white Honda Vezel bearing registration ABC 1234, admitted fault.",
        "The other motorist, in a white Honda Vezel (ABC 1234), admitted fault.",
        "A police report was lodged against the white Honda Vezel bearing registration number ABC 1234.",
        "The insured vehicle sustained rear damage. The at-fault party was a white Honda Vezel bearing registration "
        "number ABC 1234.",
        "A Honda Vezel registered as ABC 1234 is the third party vehicle.",
        "The Honda (ABC 1234) that rear-ended the stationary vehicle fled.",
        "The Honda Vezel (ABC 1234) that rear-ended the stationary vehicle fled.",
        "The white Honda Vezel ABC 1234 that rear-ended the stationary Honda Vezel fled.",
        "Photos also show a white Honda Vezel bearing registration number ABC 1234 parked nearby.",
        "The insured car was parked beside a white Honda Vezel bearing plate ABC 1234.",
        "The insured car was parked next to a white Honda Vezel bearing plate ABC 1234.",
        "The insured car was parked near a white Honda Vezel bearing plate ABC 1234.",
        "The car was parked near a white Honda Vezel bearing plate ABC 1234.",
        "The car was rear-ended by a vehicle believed to be a white Honda Vezel bearing plate ABC 1234.",
        "The vehicle was rear-ended by what appeared to be a white Honda Vezel bearing plate ABC 1234.",
        "The vehicle was rear-ended by an unknown motorist in a white Honda Vezel bearing plate ABC 1234.",
        "The vehicle was rear-ended by a motorist driving a white Honda Vezel bearing plate ABC 1234.",
        "Third party details: a white Honda Vezel bearing registration number ABC 1234.",
        "Third party: a white Honda Vezel, registration ABC 1234.",
        "Third party vehicle: the white Honda Vezel ABC 1234.",
        "The non-insured vehicle, a white Honda Vezel bearing registration number ABC 1234, rear-ended the car.",
        "The third party's insured vehicle, a white Honda Vezel (ABC 1234), rear-ended the car.",
        "A white Honda bearing registration number ABC 1234 rear-ended the stationary vehicle.",
        "The black Honda Vezel ABC 1234 rear-ended the stationary vehicle.",
    )
    side_by_side = (
        "The photos show the white Honda Vezel bearing registration number ABC 7530 X, although the reporter "
        "provided TST 1221.",
        "The white Honda Vezel bearing registration number ABC 7530 X was photographed; the reporter, however, gave "
        "TST 1221.",
        "The white Honda Vezel bearing registration number ABC 7530 X does not correspond to the registration "
        "provided.",
        "The white Honda Vezel bearing registration number ABC 7530 X is not the vehicle registered as TST 1221.",
        "The white Honda Vezel bearing registration number ABC 7530 X appears in the photos rather than TST 1221.",
        "The white Honda Vezel bearing registration number ABC 7530 X, not TST 1221 as stated, was struck from "
        "behind.",
        "Please note the white Honda Vezel bearing registration number ABC 7530 X in the photos; the claim form "
        "states TST 1221.",
        "The white Honda Vezel in the photos bears registration number ABC 7530 X, which should be verified against "
        "TST 1221.",
        "Verification is required as the white Honda Vezel bearing registration number ABC 7530 X was photographed "
        "but TST 1221 was reported.",
        "The insured Honda Vezel (Plate: ABC 7530 X) was struck from behind; the reporter listed the plate as TST "
        "1221.",
        "The insured Honda Vezel (Plate: ABC 7530 X per photos; TST 1221 per reporter) was struck from behind.",
        "The insured Honda Vezel (Plate: ABC 7530 X, reported as TST 1221) was struck from behind by another "
        "vehicle.",
        "The insured Honda Vezel (photographed plate: ABC 7530 X) was struck from behind by another vehicle.",
        "The photographed plate of the white Honda Vezel, ABC 7530 X, should be checked.",
        "The white Honda Vezel bearing registration number ABC 7530 X should be verified by the surveyor.",
        "A discrepancy was noted: the white Honda Vezel bearing registration number ABC 7530 X versus the stated "
        "TST 1221.",
        "The white Honda Vezel bearing registration number ABC 7530 X (reported as TST 1221) was struck from "
        "behind.",
        "The white Honda Vezel bearing registration number ABC 7530 X (the reporter typed TST 1221) was struck from "
        "behind.",
        "The insured white Honda Vezel bearing registration number ABC 7530 X, while the reporter typed TST 1221, "
        "was struck from behind by another vehicle.",
        "The plate number of the white Honda Vezel is ABC 7530 X but the template says TST 1221.",
        "The vehicle in the photos is a white Honda Vezel bearing registration number ABC 7530 X; the stated plate "
        "is TST 1221.",
        "The vehicle in the photos is a white Honda Vezel bearing registration number ABC 7530 X, whereas TST 1221 "
        "was stated.",
        "The insured vehicle, a white Honda Vezel bearing registration number ABC 7530 X (the reporter provided TST "
        "1221), was struck from behind by another vehicle.",
        "The white Honda Vezel bearing registration number ABC 7530 X (as seen in the photos; the reporter stated "
        "TST 1221) was struck from behind.",
        "The white Honda Vezel, photographed with plate ABC 7530 X although reported as TST 1221, was struck from "
        "behind by another vehicle.",
        "The white Honda Vezel bearing registration number ABC 7530 X (stated by the reporter as TST 1221) was "
        "struck from behind by another vehicle.",
        "The white Honda Vezel bearing registration number ABC 7530 X (given as TST 1221 in the report) was struck "
        "from behind by another vehicle.",
        "The white Honda Vezel bearing registration number ABC 7530 X, reported as TST 1221, was struck from behind "
        "by another vehicle.",
        "The white Honda Vezel bearing registration number ABC 7530 X, given by the reporter as TST 1221, was "
        "struck from behind by another vehicle.",
        "The white Honda Vezel bearing registration number ABC 7530 X (per photos) / TST 1221 (per reporter) was "
        "struck from behind.",
        "The white Honda Vezel bearing registration number ABC 7530 X or TST 1221 was struck from behind by another "
        "vehicle.",
        "The white Honda Vezel bearing registration number ABC 7530 X (also referred to as TST 1221) was struck "
        "from behind by another vehicle.",
        "The white Honda Vezel bearing registration number ABC 7530 X, which the reporter typed as TST 1221, was "
        "struck from behind by another vehicle.",
        "The white Honda Vezel bearing registration number ABC 7530 X, not TST 1221 as stated, was struck from "
        "behind.",
        "The white Honda Vezel bearing registration number ABC 7530 X rather than TST 1221 was struck from behind "
        "by another vehicle.",
    )
    for story in other_car:
        got = [clean(story, "TST 1221", not_ours=both, car=draft_car)
               for draft_car in (car, ("Honda", "Vezel", None), ("Honda", None, "White"))]
        check(got == [story] * 3, f"(review of #129 H1) {story!r}: as written -- another car's plate (also for a "
              "draft with no colour, or the make only)", got)
    cut = {
        "The insured Honda Vezel (Plate: ABC 7530 X) was struck from behind; the reporter listed the plate as "
        "TST 1221.": "The insured Honda Vezel was struck from behind.",
        "The white Honda Vezel, photographed with plate ABC 7530 X although reported as TST 1221, was struck from "
        "behind by another vehicle.": "The white Honda Vezel was struck from behind by another vehicle.",
    }
    check(set(cut) <= set(side_by_side), "...the two side-by-side sentences whose plate talk goes are on the list")
    for story in side_by_side:
        got = clean(story, "TST 1221", not_ours=read, car=car)
        check(got == cut.get(story, story) and got.count("TST 1221") <= 1 and got.count("(") == got.count(")"),
              f"(review of #129 H2/M1) {story!r}: "
              + ("the plate talk goes, the rest kept" if story in cut else
                 "as written -- the plates side by side, never 'TST 1221 ... TST 1221', never broken"), got)
    for body in ("The insured Honda Vezel (Plate: ABC 7530 X per photos; TST 1221 per reporter) was struck from behind",
                 "The white Honda Vezel bearing registration number ABC 7530 X (as seen in the photos; the reporter "
                 "stated TST 1221) was struck from behind",
                 "The insured Honda Vezel (Plate: ABC 7530 X, reported as TST 1221) was struck from behind by another "
                 "vehicle"):
        got = flow._cut_clauses(body, flow._plate_key("TST 1221"), read)
        check(got == body, f"(review of #129 M1) {body!r}: one clause -- never cut at the ';' or ',' in its "
              "brackets (it was cut to 'TST 1221 per reporter) was struck ...')", got)
    for story, want in (
            # The same make and model named as another party's anywhere in
            # the story: a bare name may be either car, and so may one beside
            # "the insured vehicle, ..." (round 2 H1); "the insured Honda
            # Vezel" is still ours.
            ("The white Honda Vezel ABC 7530 X was struck from behind by another white Honda Vezel ABC 1234.", None),
            ("The white Honda Vezel ABC 7530 X was struck from behind. The third party's Honda Vezel ABC 1234 fled.",
             None),
            ("The insured vehicle, a white Honda Vezel ABC 7530 X, was struck from behind by a white Honda Vezel "
             "ABC 1234.", None),
            ("The insured Honda Vezel ABC 7530 X was struck from behind by a white Honda Vezel ABC 1234.",
             "The insured Honda Vezel TST 1221 was struck from behind by a white Honda Vezel ABC 1234.")):
        got = clean(story, "TST 1221", not_ours=both, car=car)
        check(got == (want or story), f"(review of #129 H1) {story!r}: "
              + ("as written -- the name may be either car" if want is None else "ours rewritten, the other "
                 "car's kept"), got)
    # Review of #129, round 2. H1: a name beside "the insured car, ..."
    # after a relative word or a collision verb is the car that hit it. M1:
    # "was struck / sustained / was stationary" counts only with another
    # vehicle named after it as what hit it (both cars of a collision are
    # hit and damaged), never with our side named after it as a person.
    # L1: "involving ..." only after "collision / accident", never a
    # hit-and-run or what the police look into. ABC 1234 another car's.
    other_car_r2 = (
        "While reversing, the insured vehicle struck a stationary white Honda Vezel. The Honda Vezel bearing "
        "registration number ABC 1234 sustained damage to its front bumper.",
        "While reversing, the reporter's car hit a white Honda Vezel. The white Honda Vezel bearing registration "
        "number ABC 1234 was damaged at the rear.",
        "The insured vehicle rear-ended a white Honda Vezel at the traffic light. The white Honda Vezel bearing "
        "registration number ABC 1234 was stationary at the time.",
        "A white Honda Vezel, driven by the third party, rear-ended the insured vehicle. The Honda Vezel bearing "
        "registration number ABC 1234 was also damaged at the front.",
        "The insured vehicle was stationary when a white Honda Vezel struck it. The Honda Vezel (ABC 1234) was "
        "damaged at the front.",
        "A white Honda Vezel lost control and struck the insured vehicle. The white Honda Vezel (ABC 1234) "
        "sustained front-end damage.",
        "Two cars were involved. The white Honda Vezel bearing registration number ABC 1234 sustained front damage.",
        "The insured vehicle collided with a white Honda Vezel. The white Honda Vezel bearing registration number "
        "ABC 1234 sustained front damage.",
        "The insured vehicle was struck from behind by a white Honda Vezel. The white Honda Vezel bearing "
        "registration number ABC 1234 sustained front damage.",
        "A white Honda Vezel bearing registration number ABC 1234 was hit when the reporter reversed out of the "
        "bay.",
        "A white Honda Vezel bearing registration number ABC 1234 was struck by the policyholder while reversing.",
        "A white Honda Vezel bearing registration number ABC 1234 was struck by the claimant's vehicle while it was "
        "stationary.",
        "A white Honda Vezel bearing registration number ABC 1234 was hit by our client while parked.",
        "A white Honda Vezel bearing registration number ABC 1234 was stationary when the reporter's vehicle "
        "reversed into it.",
        "A white Honda Vezel bearing registration number ABC 1234 was stationary when it was hit.",
        "A white Honda Vezel bearing registration number ABC 1234 was damaged in the collision as well.",
        "The vehicle that struck the insured car, a white Honda Vezel (ABC 1234), fled the scene.",
        "The car that rear-ended the insured vehicle, a white Honda Vezel bearing registration number ABC 1234, did "
        "not stop.",
        "The car which hit the insured vehicle, a white Honda Vezel bearing registration number ABC 1234, was later "
        "traced.",
        "Official loss assessment report for a hit-and-run involving a white Honda Vezel bearing plate number ABC "
        "1234.",
        "Police are investigating an incident involving a white Honda Vezel bearing plate number ABC 1234.",
        "The white Honda Vezel bearing registration number ABC 1234 that was stationary in front was struck by the "
        "insured vehicle.",
        "In front, a white Honda Vezel bearing registration number ABC 1234 was stationary.",
        "The white Honda Vezel ABC 1234 was waiting at the junction when the insured vehicle hit it.",
        "The white Honda Vezel ABC 1234 was waiting at the junction when the vehicle hit it.",
        "Then a white Honda Vezel bearing registration number ABC 1234 was struck in the chain collision.",
        "In the chain collision, a white Honda Vezel bearing registration number ABC 1234 was struck as well.",
    )
    for story in other_car_r2:
        got = [clean(story, "TST 1221", not_ours=both, car=draft_car)
               for draft_car in (car, ("Honda", "Vezel", None), ("Honda", None, "White"))]
        check(got == [story] * 3, f"(review of #129 round 2) {story!r}: as written -- another car's plate (also for "
              "a draft with no colour, or the make only)", got)
    for story in ("The rear of the white Honda Vezel bearing registration number ABC 7530 X was struck.",
                  "The rear bumper of the white Honda Vezel (ABC 7530 X) was damaged."):
        got = clean(story, "TST 1221", not_ours=read, car=car)
        check(got == story, f"(review of #129 round 2 M1) {story!r}: as written -- no other vehicle named as what "
              "hit it, so it may be either car (the plate read left: the safe way to fail)", got)
    # A plate word after "the insured ..." (round 2 M1): never where another
    # car is brought in between, nor where the insured car comes after the
    # plate (on master too; review of #129 H1).
    for story in ("A white Honda Vezel bearing plate ABC 1234 hit the insured vehicle.",
                  "A car with registration ABC 1234 rear-ended the insured vehicle.",
                  "A vehicle bearing plate ABC 1234 rear-ended the insured car.",
                  "The insured vehicle was struck from behind by a white Honda Vezel bearing plate ABC 1234.",
                  "The insured vehicle was hit from behind by a car with registration ABC 1234.",
                  "The insured vehicle was struck from behind by a lorry bearing plate ABC 1234.",
                  "Plate ABC 1234 was seen on the car that hit the insured vehicle.",
                  "The insured car was parked behind a white Honda Vezel bearing plate ABC 1234.",
                  "The insured car was parked in front of a lorry bearing plate ABC 1234."):
        got = [clean(story, "TST 1221", not_ours=both, car=draft_car) for draft_car in (car, (None, None, None))]
        check(got == [story] * 2, f"(review of #129 H1) {story!r}: as written -- another car's plate (with the "
              "draft's make and model or without)", got)
    for story in ("The insured vehicle's rear plate ABC 7530 X was damaged when it was struck from behind.",
                  "The insured car, registration ABC 7530 X, was hit from behind at the junction."):
        got = clean(story, "TST 1221", not_ours=both, car=car)
        check(got == story.replace("ABC 7530 X", "TST 1221"), f"{story!r}: the reporter's plate -- 'struck from "
              "behind' is no car beside it", got)
    story = ("The insured Honda Vezel ABC 7530 X was struck from behind.\n  - Rear bumper ( cracked )\n  - Boot lid  "
             "dented [ ] at RM 2,500 , subject to approval.")
    got = clean(story, "TST 1221", not_ours=read, car=car)
    check(got == story.replace("ABC 7530 X", "TST 1221"),
          "(review of #129 L1) a plate rewritten changes the plate alone: the list's indents, '( cracked )', '[ ]' "
          "and 'RM 2,500 ,' as written", got)

    # Review of #129, round 3. M1: "the insured car, a <name> (plate)" only
    # with the insured car the subject -- not after a place or role ("The
    # vehicle behind / in front of / following ... the insured car, a ...").
    # M2: "..., the insured vehicle" after the plate only after nothing or
    # an opening phrase -- not "To avoid / Upon seeing a white Honda Vezel
    # (...), the insured car ...". M3: no chain after the plate ("... and
    # pushed into the car in front", "... which then hit our car"). L1: no
    # "involving ..." after a collision verb. L2: only a vehicle after "by"
    # hit it ("... waiting behind a bus when it was struck" has no hitter).
    # ABC 1234 another car's.
    other_car_r3 = (
        "The vehicle behind the insured car, a white Honda Vezel (ABC 1234), failed to stop.",
        "The car in front of the insured vehicle, a white Honda Vezel (ABC 1234), braked suddenly.",
        "The car following the insured vehicle, a white Honda Vezel bearing registration number ABC 1234, failed to "
        "brake.",
        "The car tailing the insured vehicle, a white Honda Vezel (ABC 1234), failed to keep a safe distance.",
        "Behind the insured vehicle, a white Honda Vezel (ABC 1234) failed to stop in time.",
        "The car responsible for the damage to the insured vehicle, a white Honda Vezel (ABC 1234), was not traced.",
        "The car approaching the insured vehicle, a white Honda Vezel (ABC 1234), did not slow down.",
        "The vehicle ahead of the insured car, a white Honda Vezel (ABC 1234), stopped abruptly.",
        "The car parked next to the insured car, a white Honda Vezel (ABC 1234), was also scratched.",
        "Swerving to avoid a white Honda Vezel bearing registration number ABC 1234, the insured vehicle struck a "
        "pillar.",
        "To avoid a white Honda Vezel (ABC 1234), the insured car braked hard.",
        "Upon seeing a white Honda Vezel (ABC 1234), the insured vehicle stopped.",
        "Unable to stop in time for a white Honda Vezel (ABC 1234), the insured car hit its rear.",
        "Having stopped for a white Honda Vezel (ABC 1234), the insured car was struck from behind.",
        "In the chain collision, a white Honda Vezel bearing registration number ABC 1234 was struck from behind by "
        "a lorry and pushed into the stationary car.",
        "A white Honda Vezel bearing registration number ABC 1234 was stationary behind a lorry when the car in "
        "front reversed into it.",
        "A white Honda Vezel bearing registration number ABC 1234 was rear-ended by another vehicle, which then hit "
        "our car.",
        "A white Honda Vezel bearing registration number ABC 1234 was hit by another vehicle and then collided with "
        "the car in front.",
        "A white Honda Vezel bearing registration number ABC 1234 was struck from behind by another vehicle and "
        "pushed into the rear of the car in front.",
        "The white Honda Vezel bearing registration number ABC 1234 was waiting behind a bus when it was struck.",
        "A white Honda Vezel bearing registration number ABC 1234 was damaged by a falling tree.",
        "The insured car was involved in a collision. Report for a collision involving a white Honda Vezel bearing "
        "plate number ABC 1234.",
        "Two-car collision involving a white Honda Vezel bearing plate number ABC 1234.",
        "Multi-vehicle collision involving a white Honda Vezel bearing plate number ABC 1234.",
        "It rear-ended the car ahead in an accident involving a white Honda Vezel bearing plate number ABC 1234.",
    )
    for story in other_car_r3:
        got = [clean(story, "TST 1221", not_ours=both, car=draft_car)
               for draft_car in (car, ("Honda", "Vezel", None), ("Honda", None, "White"))]
        check(got == [story] * 3, f"(review of #129 round 3) {story!r}: as written -- another car's plate (also for "
              "a draft with no colour, or the make only)", got)
    # More found while fixing round 3: an owner not ours before "insured", a
    # car named in object place, a second car or our side in another
    # sentence, a list or "vs" at the plate, a plate that owns what follows
    # it or has words tying it to something else, chains and "and fled",
    # whoever made the claim. Each another car's plate, or no telling
    # whose: in doubt the plate stays.
    in_doubt_r3 = (
        "The third party driver's insured vehicle ABC 1234 was also damaged.",
        "The other party's insured Honda Vezel ABC 1234 was also damaged.",
        "The other driver's insured car (ABC 1234) fled.",
        "Their insured vehicle ABC 1234 was also damaged.",
        "The lorry driver said his insured vehicle ABC 1234 was not at fault.",
        "The vehicle insured by the third party's insurer, ABC 1234, fled.",
        "A second insured car ABC 1234 was also damaged.",
        "The insured car was overtaking a car bearing plate ABC 1234 when it braked.",
        "The insured car was following a white Honda Vezel bearing plate ABC 1234 when it braked.",
        "The insured vehicle was stationary. A white Honda Vezel ABC 1234 was struck from behind by another vehicle.",
        "The insured vehicle was hit from behind. The white Honda Vezel ABC 1234 was also struck from behind by "
        "another vehicle.",
        "Then a white Honda Vezel ABC 1234 was struck from behind by another vehicle.",
        "Meanwhile, a white Honda Vezel ABC 1234 was struck from behind by another vehicle.",
        "A white Honda Vezel ABC 1234 was struck by the vehicle while it was reversing.",
        "A white Honda Vezel ABC 1234 was struck from behind by another vehicle as well.",
        "A white Honda Vezel ABC 1234 was struck from behind by another vehicle driven by the reporter's son.",
        "The insured's driver hit the white Honda Vezel ABC 1234, which was then struck by another vehicle.",
        "The white Honda Vezel ABC 1234 that the insured car hit was then struck by another vehicle.",
        "Our car hit a white Honda Vezel ABC 1234, which was then struck by a lorry.",
        "We hit a white Honda Vezel ABC 1234.",
        "The insured vehicle's driver saw a white Honda Vezel ABC 1234 being struck by another vehicle.",
        "The claimant reported that a white Honda Vezel ABC 1234 was struck from behind by another vehicle.",
        "According to the reporter, a white Honda Vezel ABC 1234 was struck from behind by another vehicle.",
        "The insured vehicle, a white Honda Vezel, was hit by the car behind, ABC 1234.",
        "The insured vehicle was hit by the car behind (ABC 1234).",
        "The insured car (a white Honda Vezel) and the car behind (ABC 1234) collided.",
        "The car that struck the insured vehicle (ABC 1234) fled.",
        "The vehicle behind the insured car (ABC 1234) failed to stop.",
        "The car that hit the insured car had plate ABC 1234.",
        "The car behind the insured vehicle bore registration number ABC 1234.",
        "The vehicle following the insured car, registration ABC 1234, failed to brake.",
        "The third party collided with the insured vehicle ABC 1234.",
        "The driver of the car behind the insured vehicle, plate ABC 1234, admitted fault.",
        "The insured vehicle was hit by a car; plate ABC 1234 was noted.",
        "The insured vehicle's driver noted the other plate ABC 1234.",
        "The insured vehicle's driver noted plate ABC 1234.",
        "The insured driver noted plate ABC 1234 on the car that fled.",
        "The insured vehicle stopped behind plate ABC 1234.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle after it hit a stationary car.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle, causing it to hit the car in "
        "front.",
        "The vehicle was stationary at the junction. A white Honda Vezel ABC 1234 was struck from behind by another "
        "vehicle.",
        "The white Honda Vezel ABC 1234 was hit by a lorry, which had earlier hit the insured car.",
        "The white Honda Vezel ABC 1234 was rear-ended by another car at the same junction where the insured car "
        "stopped.",
        "Witnesses said the white Honda Vezel ABC 1234 was struck by another vehicle.",
        "At the scene, a white Honda Vezel ABC 1234 was struck from behind by another vehicle and fled.",
        "The white Honda Vezel ABC 1234 was rear-ended by a taxi, and the taxi driver then hit the insured car.",
        "The white Honda Vezel ABC 1234, which was rear-ended by another car, was not the insured vehicle.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle; the reporter's car was not "
        "involved.",
        "The insured vehicle, a white Honda Vezel (ABC 1234 belonged to the other car), was struck.",
        "The white Honda Vezel (ABC 1234), the insured vehicle's attacker, fled.",
        "The white Honda Vezel (ABC 1234), the insured car's twin, was parked nearby.",
        "The insured vehicle, a white Honda Vezel, ABC 1234's victim, was struck.",
        "The insured vehicle ABC 1234's driver was the third party.",
        "The insured vehicle (ABC 1234 was the third party's plate) was struck.",
        "The insured vehicle, registration ABC 1234 according to the third party, was struck.",
        "Insured vehicle: TST 1221. Third party vehicle: white Honda Vezel ABC 1234.",
        "The insured car hit the white Honda Vezel ABC 1234.",
        "The insured car and the white Honda Vezel ABC 1234 were both damaged.",
        "In the collision, the insured vehicle and a white Honda Vezel ABC 1234 were damaged.",
        "A report for an accident involving a white Honda Vezel bearing plate number ABC 1234 was lodged by the "
        "other driver.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234 and the insured vehicle.",
        "The insured vehicle, not ABC 1234, was struck.",
        "The insured vehicle, unlike ABC 1234, was undamaged.",
        "The insured vehicle or ABC 1234 caused the collision.",
        "The insured vehicle vs ABC 1234.",
        "The insured vehicle (vs ABC 1234) was struck.",
        "The insured vehicle, a white Honda Vezel, and ABC 1234 collided.",
        "The insured vehicle, a white Honda Vezel, was struck by ABC 1234.",
        "The insured vehicle - then ABC 1234 - was struck.",
        "Insured vehicle vs third party: ABC 1234.",
        "The insured vehicle collided with: ABC 1234.",
        "The insured vehicle, ABC 1234 and a lorry collided.",
        "The insured vehicle, ABC 1234, and a lorry collided.",
        "The insured vehicle, ABC 1234, WXY 5678 and a lorry were involved.",
        "A white Honda Vezel ABC 1234, the insured vehicle, and a lorry collided.",
        "The insured vehicle, a white Honda Vezel ABC 1234, and a lorry collided.",
        "The insured car hit a white Honda Vezel. The white Honda Vezel ABC 1234 was struck from behind by another "
        "vehicle.",
        "A white Honda Vezel ABC 1234 was struck from behind by another vehicle, driven by the insured.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle driven by the person who made "
        "this claim.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle driven by the policy owner.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle driven by the client.",
        "The driver was reversing out of a parking bay. The white Honda Vezel ABC 1234 was struck from behind by "
        "another vehicle.",
        "The Vezel reversed. The white Honda Vezel ABC 1234 was struck from behind by another vehicle.",
        "Two white Honda Vezels were involved. The white Honda Vezel ABC 1234 was struck from behind by another "
        "vehicle.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle. The other white Honda Vezel was "
        "not damaged.",
        "The insured vehicle's victim ABC 1234 was a white Honda Vezel.",
        "The insured vehicle hit the rear of ABC 1234.",
        "The insured vehicle, while ABC 1234 was stationary, reversed.",
        "The insured vehicle (whose driver noted ABC 1234) was struck.",
        "The insured vehicle, plate ABC 1234 of the other car, was struck.",
        "The insured white Honda Vezel, behind ABC 1234, was struck.",
        "The insured white Honda Vezel struck ABC 1234.",
        "The insured white Honda Vezel and ABC 1234 collided.",
        "The insured white Honda Vezel or ABC 1234 was at fault.",
        "The insured vehicle's rear plate ABC 1234 and the lorry's plate were damaged.",
        "The insured vehicle (plate ABC 1234, as read from the lorry) was struck.",
        "The insured vehicle (ABC 1234 being the lorry) was struck.",
        "The insured vehicle, ABC 1234's opponent, was struck.",
        "The reporter's car ABC 1234 driver fled.",
        "The insured vehicle ABC 1234 driver fled.",
        "Kenderaan yang diinsuranskan dan ABC 1234 berlanggar.",
        "Kenderaan yang diinsuranskan ABC 1234 dan lori berlanggar.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234. The vehicle that hit it fled.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234. The car in front braked.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234. It was hit by the insured car.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234. It was hit by the car.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234. The car struck it from behind.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234. The vehicle reversed into it.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234. The other driver fled.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234. Both vehicles were damaged.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234. A lorry was involved.",
        "Official loss assessment report for a collision involving a white Honda Vezel bearing plate number ABC "
        "1234. The Vezel was parked.",
        "The car struck it from behind. Official loss assessment report for a collision involving a white Honda "
        "Vezel bearing plate number ABC 1234.",
        "The vehicle was stationary. Official loss assessment report for a collision involving a white Honda Vezel "
        "bearing plate number ABC 1234.",
        "It reversed into the junction. The white Honda Vezel ABC 1234 was struck from behind by another vehicle.",
        "The vehicle was stationary at the junction. The white Honda Vezel ABC 1234 was struck from behind by "
        "another vehicle.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle. The car that hit it was a white "
        "Honda Vezel too.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle. Our client was not involved.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle. The Vezel then hit a wall.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle. It then hit the car in front.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle. The vehicle then collided with a "
        "wall.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle. The insured driver saw it happen.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle. The driver of the car behind "
        "fled.",
        "The white Honda Vezel ABC 1234 was struck from behind by another vehicle. A second car was damaged.",
        "We were stopped at the lights. The white Honda Vezel ABC 1234 was struck from behind by another vehicle.",
    )
    for story in in_doubt_r3:
        got = [clean(story, "TST 1221", not_ours=both, car=draft_car)
               for draft_car in (car, ("Honda", "Vezel", None), ("Honda", None, "White"))]
        check(got == [story] * 3, f"(round 3) {story!r}: as written -- another car's plate, or no telling whose (also "
              "for a draft with no colour, or the make only)", got)
    # The trial-2 shape, alone in its story, is still ours (kept on purpose
    # in round 3: "collision involving" a car named so, nothing else said).
    story = ("Official loss assessment report for a collision involving a white Honda Vezel bearing plate number "
             "ABC 1234.")
    got = clean(story, "TST 1221", not_ours=both, car=car)
    check(got == story.replace("ABC 1234", "TST 1221"), f"(review of #129 round 3) {story!r}: the reporter's plate -- "
          "the trial-2 shape, kept on purpose", got)
    # Insured wordings round 3 no longer takes (safe misses: a vehicle word
    # before the name, or "Damage to the insured vehicle, a ..." -- the
    # insured car's, but not the subject).
    for story in ("The vehicle, a white Honda Vezel bearing registration number ABC 7530 X, was struck from behind by "
                  "another vehicle.",
                  "The subject vehicle, a white Honda Vezel (ABC 7530 X), was struck from behind by another vehicle.",
                  "Damage to the insured vehicle, a white Honda Vezel (ABC 7530 X), was caused by another car."):
        got = clean(story, "TST 1221", not_ours=read, car=car)
        check(got == story, f"(review of #129 round 3) {story!r}: as written -- no longer taken (the plate read "
              "left: the safe way to fail)", got)
    # ...and what round 3 still takes: the car alone in its story, the
    # other sentences naming no vehicle but "the vehicle" going back to it.
    for story in ("The collision happened at a traffic light. The white Honda Vezel ABC 7530 X was struck from behind "
                  "by another vehicle.",
                  "The white Honda Vezel ABC 7530 X was struck from behind by another vehicle. The rear bumper was "
                  "dented.",
                  "According to witnesses, the white Honda Vezel ABC 7530 X was struck from behind by another "
                  "vehicle."):
        got = clean(story, "TST 1221", not_ours=read, car=car)
        check(got == story.replace("ABC 7530 X", "TST 1221"), f"(round 3) {story!r}: the reporter's plate -- the "
              "car alone in its story, hit by another vehicle", got)
    # Review of #129 round 4 M2: a long list of commas before "the insured
    # vehicle" is read in one pass. _OPENINGS tried every split of the
    # spaces after the commas: 15.7 s for 25 commas, the whole bot stopped
    # meanwhile (the regex engine holds the interpreter); 40 took hours.
    parts = ", ".join(["front bumper", "grille", "bonnet", "left headlamp", "right headlamp", "left fender",
                       "right fender", "windscreen", "radiator", "condenser"] * 4)
    for story, want in ((f"Upon inspection, damage was noted to the {parts} and rear skirt of the insured vehicle "
                         "ABC 7530 X.", "as written"),
                        (f"Upon inspection, {parts}, the insured vehicle ABC 7530 X was struck from behind.",
                         "TST 1221")):
        started = time.perf_counter()
        got = clean(story, "TST 1221", not_ours=read, car=car)
        took = time.perf_counter() - started
        check(took < 1.0 and got == (story if want == "as written" else story.replace("ABC 7530 X", want)),
              f"(review of #129 round 4 M2) a story with {story.count(',')} commas before 'the insured vehicle': "
              f"{want}, in well under 1 s (took {took:.4f} s)", (took, got[-60:]))
    # ...and the same kind of slip after the plate: "\s*\)?\s*,?\s*" (here
    # since round 1) tried every split of a run of spaces three ways, 1.7 s
    # for 400 spaces and 3 minutes for 2,000; now one way, as on master.
    story = "The white Honda Vezel ABC 7530 X" + " " * 600 + "was struck from behind by another vehicle."
    started = time.perf_counter()
    got = clean(story, "TST 1221", not_ours=read, car=car)
    took = time.perf_counter() - started
    check(took < 1.0 and got == story.replace("ABC 7530 X", "TST 1221"),
          f"(review of #129 round 4 M2) 600 spaces after the plate: the reporter's plate, in well under 1 s (took "
          f"{took:.4f} s)", (took, got[-60:]))
    started = time.perf_counter()
    found = [flow._OPENINGS.fullmatch("a, " * 40 + tail) for tail in ("x (", "the ")]
    took = time.perf_counter() - started
    check(took < 0.5 and found[0] is None and found[1] is not None,
          f"(review of #129 round 4 M2) _OPENINGS on 40 commas: no match / a match, in one pass (took {took:.4f} s)",
          (took, found))

    # _story_for, end to end (review of #129 H1): an earlier draft read the
    # other car's plate ABC 1234 as the car's (session.read_plates); this
    # draft's story names that car, with no third-party plate or with one.
    story = ("While stationary at a traffic light, the vehicle was struck from behind. The other vehicle, a white "
             "Honda Vezel bearing registration number ABC 1234, then fled.")
    words = "Vehicle Plate: TST 1221\nWhat happened: Hit from behind by another car while stopped at a traffic light."
    for tp_plate in (None, "ABC 1234"):
        draft = SecurityIncidentDraft(
            description=story, third_party_info=ThirdPartyInfo(plate_number=tp_plate),
            vehicle_info=VehicleInfo(plate_number="TST 1221", make="Honda", model="Vezel", color="White"))
        chat = SimpleNamespace(vehicle_plate="TST 1221", replaced_plates=set(), read_plates={"ABC 1234"},
                               draft=SecurityIncidentDraft(description="earlier"))
        got = flow._story_for(draft, {"vehicle_info": {"plate_number": "WXY 9876"}}, words, chat, {})
        check(got == story, f"_story_for, an old read of the other car's plate kept, third-party plate {tp_plate}: "
              "the other car's plate as written", got)
    # ...and the striking car named beside "the insured car, ..." (round 2
    # H1, round 3 M1/M2), with the third party's car unknown or the same
    # make and model.
    for story in (s for s in other_car_r2 + other_car_r3
                  if re.search(r"insured (?:car|vehicle), a\b|, the insured (?:car|vehicle)\b", s)):
        for tp_car in (None, "Honda Vezel"):
            draft = SecurityIncidentDraft(
                description=story, third_party_info=ThirdPartyInfo(make_model=tp_car),
                vehicle_info=VehicleInfo(plate_number="TST 1221", make="Honda", model="Vezel", color="White"))
            chat = SimpleNamespace(vehicle_plate="TST 1221", replaced_plates=set(), read_plates={"ABC 1234"},
                                   draft=SecurityIncidentDraft(description="earlier"))
            got = flow._story_for(draft, {"vehicle_info": {"plate_number": "WXY 9876"}}, words, chat, {})
            check(got == story, f"_story_for, {story[:45]!r}..., the third party's car {tp_car!r}: the striking "
                  "car's plate as written (review of #129 round 2 H1)", got)
    # The third party's car of the same make or model (this draft's or the
    # one before's make_model): no bare name; "the insured ..." still ours.
    for tp_car, on_earlier in (("Honda Vezel", False), ("Honda City", False), ("white Honda Vezel", True),
                               ("Proton Saga", False), (None, False)):
        bare_off = tp_car is not None and "Honda" in tp_car
        for story in (trial[0], trial[2]):
            tp = ThirdPartyInfo(make_model=tp_car)
            draft = SecurityIncidentDraft(
                description=story, third_party_info=None if on_earlier else tp,
                vehicle_info=VehicleInfo(plate_number="TST 1221", make="Honda", model="Vezel", color="White"))
            chat = SimpleNamespace(vehicle_plate="TST 1221", replaced_plates=set(), read_plates={"ABC 7530 X"},
                                   draft=SecurityIncidentDraft(description="earlier",
                                                               third_party_info=tp if on_earlier else None))
            got = flow._story_for(draft, {"vehicle_info": {"plate_number": "ABC 7530 X"}}, words, chat, {})
            want = story if bare_off and story is trial[0] else story.replace("ABC 7530 X", "TST 1221")
            check(got == want, f"_story_for, the third party's car {tp_car!r}"
                  + (" (on the draft before)" if on_earlier else "") + f", {story[:40]!r}...: "
                  + ("as written -- a bare 'the white Honda Vezel' may be theirs" if want == story else
                     "the reporter's plate"), got)


async def check_keep_unnamed_parts() -> None:
    print("29. (F6) TELEGRAM_KEEP_UNNAMED_PARTS: a redraft after damage words changes only the parts they name")
    three = {1: ["Boot Lid"], 2: ["Rear Bumper"], 3: ["Engine Undercover"]}

    for switch in ("off", "on"):
        on = switch == "on"
        with switches(telegram_keep_unnamed_parts=switch):
            out = await first_draft(shows=three, sev={"Engine Undercover": "Severe"})
            AI["drop"] = "Engine Undercover"
            await text(out, "the boot lid dent is deep")
            want = ["Boot Lid", "Rear Bumper", "Engine Undercover"] if on else ["Boot Lid", "Rear Bumper"]
            check(parts() == want and session().draft.damaged_parts == want
                  and session().draft.severity_level == ("Severe" if on else "Moderate"),
                  f"{switch}: 'the boot lid dent is deep', the re-read dropping the engine undercover: "
                  + ("kept, the overall still Severe" if on else "gone (the re-read's list stands, as before)"),
                  (parts(), session().draft.severity_level))
            AI["drop"] = None
            await text(out, "the rear bumper is scratched too")
            check(parts() == ["Boot Lid", "Rear Bumper", "Engine Undercover"],
                  f"{switch}: a later re-read listing it again: once", parts())

            out = await first_draft(photos=2, shows={1: ["Boot Lid"], 2: ["Rear Bumper"]})
            AI.update(shows={1: ["Boot Lid"], 2: ["Rear Bumper", "Rear End Panel"]}, sev={"Rear End Panel": "Severe"})
            await text(out, "the boot lid dent is deep")
            want = ["Boot Lid", "Rear Bumper", "Rear End Panel"]
            check(parts() == want and session().draft.damaged_parts == want
                  and session().draft.severity_level == "Severe",
                  f"{switch}: the re-read adding a part nobody named, from an old photo: added, as before (round 2 "
                  "M3: F6 never blocks an addition)", (parts(), session().draft.severity_level))
            await text(out, "the rear end panel is dented too")
            check(parts() == ["Boot Lid", "Rear Bumper", "Rear End Panel"],
                  f"{switch}: 'the rear end panel is dented too': listed", parts())

            out = await first_draft(photos=2, shows={1: ["Boot Lid"], 2: ["Rear Bumper"]})
            AI["shows"] = {1: ["Boot Lid"], 2: ["Rear Bumper", "Rear End Panel"], 3: ["Left Tail Lamp"]}
            await album(out, 1, f"f6-{switch}", caption="the boot lid dent is deeper")
            want = ["Boot Lid", "Rear Bumper", "Rear End Panel", "Left Tail Lamp"]
            check(parts() == want, f"{switch}: a photo captioned about the damage: the parts the re-read adds are "
                  "added, as before", parts())

            # Round 2 M3: a part the reporter adds by a name the code doesn't
            # know is added, on as off.
            for words, part in (("the trunk is dented too", "Boot Lid"),
                                ("the side skirt is scratched too", "Left Sill Panel"),
                                ("the left mudguard is dented too", "Left Front Fender")):
                out = await first_draft(photos=2, shows={1: ["Rear Bumper"], 2: ["Engine Undercover"]})
                AI["shows"] = {1: ["Rear Bumper", part], 2: ["Engine Undercover"]}
                await text(out, words)
                check(parts() == ["Rear Bumper", part, "Engine Undercover"],
                      f"{switch}: {words!r}, the re-read adding the {part}: added, as before", parts())

            # Round 1 M2: words saying the parts they name are the only ones,
            # or naming a part by another name -- the re-read's list stands,
            # on or off: no part comes back unasked.
            for words, shows, drop, want in (
                ("only the boot lid is damaged, nothing else", {1: ["Boot Lid"]}, None, ["Boot Lid"]),
                ("the rest are old damage, only the boot lid dent is new", {1: ["Boot Lid"]}, None, ["Boot Lid"]),
                ("boot lid je yang kemek", {1: ["Boot Lid"]}, None, ["Boot Lid"]),
                # Round 2 M3: any talk of the other parts.
                ("the other parts are not damaged", {1: ["Boot Lid"]}, None, ["Boot Lid"]),
                ("the boot lid dent is deep, the others are fine", {1: ["Boot Lid"]}, None, ["Boot Lid"]),
                ("the boot lid dent is deep, lain-lain ok", {1: ["Boot Lid"]}, None, ["Boot Lid"]),
                ("boot lid is dented, semua lain tak rosak", {1: ["Boot Lid"]}, None, ["Boot Lid"]),
                ("boot lid dented, that's all", {1: ["Boot Lid"]}, None, ["Boot Lid"]),
                ("the boot lid dent is new, other damage is old", {1: ["Boot Lid"]}, None, ["Boot Lid"]),
                ("the tailgate is not damaged", None, "Boot Lid", ["Rear Bumper", "Engine Undercover"]),
                ("the back door dent is old, ignore it", None, "Boot Lid", ["Rear Bumper", "Engine Undercover"]),
            ):
                out = await first_draft(shows=three)
                AI.update(shows=shows or three, drop=drop)
                await text(out, words)
                check(parts() == want and session().draft.damaged_parts == want,
                      f"{switch}: {words!r}, the re-read listing {want}: that list, nothing put back", parts())
            # Trial prep M3: words pointing to a part by a photo, a side or
            # an area, or by a Malay name -- nothing put back, on as off.
            for words, part in (("photo 3 damage is old, not from this accident", "Left Tail Lamp"),
                                ("the damage on the left side is old", "Left Tail Lamp"),
                                ("the reflector thing on the left is fine", "Left Tail Lamp"),
                                ("the boot lid dent is deep, cermin sisi tak rosak", "Left Wing Mirror"),
                                ("the boot lid dent is deep, spion ok", "Left Wing Mirror"),
                                # Second review of #126: a part's name the
                                # naming rules don't know still points to a
                                # side.
                                ("cermin depan ok, boot lid kemek teruk", "Front Windscreen"),
                                ("the boot lid dent is deep, kaca belakang ok", "Rear Windscreen"),
                                ("the boot lid dent is deep, tayar depan ok", "Left Front Tyre"),
                                ("the boot lid dent is deep, roda belakang ok", "Left Rear Wheel"),
                                ("the boot lid dent is deep, tingkap belakang ok", "Left Rear Door Glass"),
                                ("front glass old", "Front Windscreen"),
                                ("left mudguard is old", "Left Front Fender")):
                out = await first_draft(shows={1: ["Boot Lid"], 2: ["Rear Bumper"], 3: [part]})
                AI["drop"] = part
                await text(out, words)
                check(parts() == ["Boot Lid", "Rear Bumper"],
                      f"{switch}: {words!r}, the re-read dropping the {part}: not put back", parts())
            # ...not by courtesy words opening or closing a message, nor a
            # side word in a part's name (review of #126 L1): on, the part
            # comes back; "the left side ok" still calls the side fine.
            for words in ("ok the rear bumper crack is longer", "good morning the rear bumper scratch is longer",
                          "the boot lid dent on the left side is deep ok",
                          "rear bumper crack bigger than in photo 2 ok", "ok boss boot lid kemek teruk sebelah kiri",
                          "ok the crack on the left is longer", "the rear bumper is fine, the boot lid dent is deeper"):
                out = await first_draft(shows=three)
                AI["drop"] = "Engine Undercover"
                await text(out, words)
                want = ["Boot Lid", "Rear Bumper", "Engine Undercover"] if on else ["Boot Lid", "Rear Bumper"]
                check(parts() == want, f"{switch}: {words!r}, the re-read dropping the engine undercover: "
                      + ("kept" if on else "gone, as before") + " (review of #126 L1)", parts())
            out = await first_draft(shows={1: ["Boot Lid"], 2: ["Rear Bumper"], 3: ["Left Wing Mirror"]})
            AI["drop"] = "Left Wing Mirror"
            await text(out, "the boot lid dent is deep, cermin depan retak")
            want = ["Boot Lid", "Rear Bumper"] + (["Left Wing Mirror"] if on else [])
            check(parts() == want, f"{switch}: 'the boot lid dent is deep, cermin depan retak' (the windscreen), "
                  "the re-read dropping the wing mirror: " + ("kept" if on else "gone, as before"), parts())
            for words in ("the boot lid dent is deep, the left side ok", "the boot lid dent is deep, the left side is ok",
                          "ok the boot lid dent is deep, the left side looks good"):
                out = await first_draft(shows={1: ["Boot Lid"], 2: ["Rear Bumper"], 3: ["Left Tail Lamp"]})
                AI["drop"] = "Left Tail Lamp"
                await text(out, words)
                check(parts() == ["Boot Lid", "Rear Bumper"],
                      f"{switch}: {words!r}, the re-read dropping the left tail lamp: not put back", parts())
            front = {1: ["Front Bumper"], 2: ["Left Headlamp"], 3: ["Bonnet"]}
            for words, drop in (("the hood is fine, the bumper dent is deep", "Bonnet"),
                                ("the headlight is fine, the bumper dent is deep", "Left Headlamp"),
                                ("lampu depan kiri ok, bumper kemek teruk", "Left Headlamp")):
                out = await first_draft(shows=front)
                AI["drop"] = drop
                await text(out, words)
                want = [part for part in ("Front Bumper", "Left Headlamp", "Bonnet") if part != drop]
                check(parts() == want, f"{switch}: {words!r}, the re-read dropping the {drop}: not put back", parts())

            out = await first_draft(shows=three)
            await text(out, "the engine undercover is not damaged")
            check(parts() == ["Boot Lid", "Rear Bumper"] and session().damage_taken_out == {"Engine Undercover"},
                  f"{switch}: 'the engine undercover is not damaged', the re-read dropping it: off, taken out",
                  (parts(), session().damage_taken_out))
            AI["stubborn"] = True
            await text(out, "the boot lid dent is deep")
            check(parts() == ["Boot Lid", "Rear Bumper"], f"{switch}: ...a stubborn re-read listing it again: "
                  "still off", parts())

            out = await first_draft(shows=three, stubborn=True)
            sent = len(out.markups)
            await text(out, "the rear bumper is not damaged")
            asked = questions(out, sent)
            check([said for said, _, _ in asked] == ["Take Rear Bumper off the list?"]
                  and parts() == ["Boot Lid", "Rear Bumper", "Engine Undercover"],
                  f"{switch}: 'the rear bumper is not damaged', the re-read keeping it: kept, the chat asks", asked)
            edited = len(out.edits)
            await tap(out, asked[0][2][0] if asked else "")
            check(parts() == ["Boot Lid", "Engine Undercover"], f"{switch}: ...Yes: off the list", parts())
            answered = edits(out, edited)
            undo = answered[0][2][0] if answered and answered[0][2] else ""
            await tap(out, undo)
            check(parts() == ["Boot Lid", "Rear Bumper", "Engine Undercover"] and not session().removed_by_tap,
                  f"{switch}: ...Undo: back where it was", parts())
            await text(out, "the boot lid dent is deep")
            check(parts() == ["Boot Lid", "Rear Bumper", "Engine Undercover"],
                  f"{switch}: ...then damage words, the re-read listing it: kept, once", parts())

            out = await first_draft(shows=three, stubborn=True)
            sent = len(out.markups)
            await text(out, "the rear bumper is not damaged")
            asked = questions(out, sent)
            await tap(out, asked[0][2][0] if asked else "")
            await text(out, "the boot lid dent is deep")
            check(parts() == ["Boot Lid", "Engine Undercover"],
                  f"{switch}: ...Yes, then damage words, the re-read listing it again: still off", parts())
            out = await first_draft(shows=three, stubborn=True)
            sent = len(out.markups)
            await text(out, "the rear bumper is not damaged")
            asked = questions(out, sent)
            await tap(out, asked[0][2][1] if asked else "")
            sent = len(out.markups)
            await text(out, "the boot lid dent is deep")
            check(parts() == ["Boot Lid", "Rear Bumper", "Engine Undercover"] and not questions(out, sent),
                  f"{switch}: ...No: kept, and not asked again", parts())

            out = await first_draft(photos=2, template=NO_SIDE_TEMPLATE,
                                    shows={1: ["Right Front Door"], 2: ["Front Bumper"]})
            AI["shows"] = {1: ["Left Front Door"], 2: ["Front Bumper"]}
            await text(out, "it's the left door, not the right one")
            check(parts() == ["Left Front Door", "Front Bumper"],
                  f"{switch}: 'it's the left door, not the right one': the left door, the right one not kept", parts())

            out = await first_draft(shows=three, sev={"Engine Undercover": "Severe"})
            AI.update(drop="Engine Undercover", level="Minor")
            await text(out, "severity should be minor")
            check(session().draft.severity_level == "Minor"
                  and ("Engine Undercover" in parts()) == on,
                  f"{switch}: 'severity should be minor': the reporter's level stands"
                  + (", the undercover kept" if on else ""), (parts(), session().draft.severity_level))

    named_any = flow._named_any
    for key, words, want in (("Boot Lid", "the tailgate is not damaged", True), ("Bonnet", "the hood is fine", True),
                             ("Left Headlamp", "the headlight is fine", True),
                             ("Left Headlamp", "lampu depan kiri ok", True),
                             ("Left Tail Lamp", "the tail light is cracked", True),
                             ("Rear Bumper", "the boot lid dent is deep", False),
                             ("Engine Undercover", "the boot lid dent is deep", False),
                             ("Bonnet", "the neighbourhood carpark", False),
                             ("Left Wing Mirror", "cermin sisi tak rosak", True),
                             ("Left Wing Mirror", "spion ok", True),
                             ("Right Wing Mirror", "the side mirror is fine", True),
                             ("Left Wing Mirror", "cermin depan retak", False),
                             ("Left Wing Mirror", "cermin belakang pecah", False),
                             ("Left Wing Mirror", "cermin kiri pecah", True)):
        check(named_any(key, words) == want, f"{words!r} names the {key}: {want}", named_any(key, words))
    fine = flow._points_at_fine
    for words, want in (("ok the rear bumper crack is longer", False),
                        ("good morning the rear bumper scratch is longer", False),
                        ("the boot lid dent on the left side is deep ok", False),
                        ("rear bumper crack bigger than in photo 2 ok", False),
                        ("ok boss boot lid kemek teruk sebelah kiri", False),
                        ("the left door is fine", False), ("ok the crack on the left is longer", False),
                        ("the rear bumper is fine, the boot lid dent is deeper", False),
                        ("photo 3 damage is old, not from this accident", True),
                        ("the reflector thing on the left is fine", True),
                        ("the left side ok", True), ("the left side is ok", True),
                        ("the dent on the left side is ok", True), ("photo 2 ok", True), ("kiri ok", True),
                        ("the boot lid dent is deep\nthe left side ok", True),
                        ("cermin depan ok, boot lid kemek teruk", True), ("kaca belakang ok", True),
                        ("tayar depan ok", True), ("roda belakang ok", True), ("tingkap belakang ok", True),
                        ("front glass old", True), ("left mudguard is old", True)):
        check(fine(words) == want, f"{words!r} points to parts as old or fine: {want} (trial prep M3, review of "
              "#126 L1)", fine(words))


async def check_switches_off() -> None:
    print("30. TELEGRAM_PLATE_FROM_WORDS, TELEGRAM_STORY_CLEAN, TELEGRAM_KEEP_UNNAMED_PARTS, TELEGRAM_PLATE_CHECK off "
          "(the default): build_draft and the chat as before -- none of F4-F6's or M4's code runs")
    from app import config
    from app.ai import profile

    check(all(getattr(config.Settings(), name) == "off" == getattr(flow.settings, name) for name in SWITCHES)
          and all(getattr(config.Settings(**{name: " ON "}), name) == "on" for name in SWITCHES)
          and all(getattr(config.Settings(**{name: ""}), name) == "off" for name in SWITCHES),
          "the four switches: off by default, 'on' / 'off' read as the other switches are")
    check(all(profile.INCLUDED_WHEN_ON.get(name) == "off" and name not in profile.values()
              and profile.values(config.Settings(**{name: "on"})).get(name) == "on" for name in SWITCHES),
          "...each in the detection profile only once on (off: the id as before)")
    ran: list = []

    def never(name):
        def run(*_args, **_kw):
            ran.append(name)
            raise AssertionError(f"{name} ran with its switch off")
        return run

    new_code = ("_plate_from_words", "_plate_spans", "_corrects_plate", "_just_plate", "_denied_in_chat",
                "_bare_plate_ok", "_said_as_others", "_third_party_plates", "_story_for", "_clean_story",
                "_cut_clauses", "_stands_for_ours", "_drop_vins", "_plates_at", "_named_ours", "_named_ours_patterns",
                "_car_names", "_clause_joins", "_clause_in_story", "_names_other_party", "_tidy_sentence",
                "_keep_unnamed_parts", "_named_any",
                "_points_at_fine", "_without_courtesy", "_without_known_part_names",
                # M4's (flow and the chat's own).
                "check_plate", "confirm_plate", "fix_plate", "plate_typed", "plate_question_live",
                "plate_question_open", "set_plate_check", "take_typed_plate", "_check_key", "_plate_differs",
                "plate_after_fix", "plate_only", "is_plate_given", "caption_answers_fix",
                # F4 with M4 (trial 23 Dec 2026, review of #139).
                "words_plate_taken", "_words_answer")
    chat_code = ("check_plate", "confirm_plate", "fix_plate", "plate_question_live",
                 "plate_question_open", "take_typed_plate", "_ask_plate", "_plate_answer", "_plate_toast", "_plate_tap",
                 "_shown_plate", "_plate_text", "_said_plainly", "_edit_plate_question", "plate_after_fix",
                 "plate_only", "is_plate_given", "caption_answers_fix", "words_plate_taken")
    with switches(), mock.patch.multiple(flow, **{name: never(name) for name in new_code}), \
            mock.patch.multiple(tg, **{name: never(f"tg.{name}") for name in chat_code}):
        out = await first_draft(facts=True, deaf_plate=True, shows=REAR)
        await text(out, "plate salah, TST 9999")
        check(typed()[0] == "TST 4321" and "vehicle_plate" not in session().typed_pins,
              "'plate salah, TST 9999', the read giving the typed plate back: the typed plate, as before", typed())
        out = await first_draft(facts=True, shows=REAR)
        await text(out, "the plate is actually TST 9999")
        check(typed()[0] == "TST 9999" and "vehicle_plate" in session().typed_pins,
              "'the plate is actually TST 9999', the read giving it: TST 9999, pinned, as before", typed())
        for words in NOT_OURS[:2]:
            out = await first_draft(facts=True, shows=REAR, plate="WXY 5678")
            await text(out, words)
            check(typed()[0] == "WXY 5678", f"{words!r}, the read giving WXY 5678 as the car's: the read's, as "
                  "before (the switch on keeps the typed plate)", typed())
        out = await first_draft(facts=True, plate="WXY 1234", story=STORY, shows=REAR)
        await text(out, "the boot lid is dented")
        check(session().draft.description == STORY and STORY in last_summary(out)
              and not session().replaced_plates and not session().read_plates,
              "a story with the photo's plate, a VIN and 'misreported': as the AI wrote it, byte for byte; no plates "
              "kept on the session", session().draft.description)
        await text(out, "confirm")
        check((last_filed() or {}).get("description") == STORY, "...and filed as written",
              (last_filed() or {}).get("description"))
        named = ("The insured white Honda Vezel bearing registration number ABC 7530 X was struck from behind by "
                 "another vehicle.")
        out = await first_draft(facts=True, plate="ABC 7530 X", story=named, shows=REAR,
                                car={"make": "Honda", "model": "Vezel", "color": "White"})
        check(session().draft.description == named,
              "the trial's story (20 Dec 2026), the car named by make and model: as the AI wrote it, byte for byte",
              session().draft.description)
        out = await first_draft(shows={1: ["Boot Lid"], 2: ["Rear Bumper"], 3: ["Engine Undercover"]})
        AI["drop"] = "Engine Undercover"
        await text(out, "the boot lid dent is deep")
        check(parts() == ["Boot Lid", "Rear Bumper"], "damage words, the re-read dropping a part: its list, as before",
              parts())
        # M4 off: the read WXY 1234 against the typed TST 4321.
        out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
        await text(out, "the boot lid is dented")
        sent = list(out.sent)
        await tap(out, "pl:0123abcd:y")
        check(not plate_questions(out) and session().draft.plate_check is None
              and "plate_check" not in session().draft.model_dump() and out.sent == sent and not out.edits
              and session().plate_check == state.PlateCheck(),
              "M4 off: a plate read that differs from the typed one asks nothing, the draft has no plate check, a "
              "'pl:' tap does nothing", (out.sent[len(sent):], session().draft.plate_check))
        filed = filed_count()
        await text(out, "yes")
        check(filed_count() == filed + 1 and "plate_check" not in (last_filed() or {}),
              "...a typed 'yes' files it at once, as before, and the filed case has none", last_filed())
        out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
        await photo(out, caption="Vehicle Plate: TST 2222")
        check(typed()[0] == "TST 2222" and session().draft.plate_check is None
              and session().plate_check == state.PlateCheck() and not plate_questions(out),
              "M4 off: a photo captioned 'Vehicle Plate: TST 2222' in review: the plate set, nothing asked, no plate "
              "check, as before", (typed(), session().draft.plate_check))
    check(ran == [], "...and none of F4-F6's or M4's code ran", ran)


# --- M4: the plate given against the plate the AI read -------------------------

PLATE_ASKED = "The number plate in your photos"


def plate_questions(out: Outbox, since: int = 0) -> list[tuple[str, list[str], list[str]]]:
    """The plate questions sent after the first `since` messages: (text,
    button labels, button data)."""
    return questions(out, since, ask=PLATE_ASKED)


async def check_plate_check() -> None:
    print("32. (M4) TELEGRAM_PLATE_CHECK on: the plate given against the plate the AI read -- one neutral line in "
          "the PDF, one question in the chat")
    with switches(telegram_plate_check="on"), mock.patch.object(tg, "render_pdf", html_render_pdf):
        await plate_check_on()


async def plate_check_on() -> None:
    from app.rendering import renderer

    line, confirmed = renderer.PLATE_CHECK_LINE, renderer.PLATE_CHECK_CONFIRMED
    ask = tg.PLATE_ASK.format(plate="TST 4321")

    # The same plate, spacing and case aside: nothing.
    for read in ("TST 4321", "tst4321", "TST4321", "Tst-4321", "TST 432I", "tst 432i"):
        out = await first_draft(facts=True, plate=read, shows=REAR)
        await text(out, "the boot lid is dented")
        check(session().ai_draft["vehicle_info"]["plate_number"] == read and not plate_questions(out)
              and session().draft.plate_check is None and "plate_check" not in session().draft.model_dump(),
              f"the read {read!r}, the typed TST 4321: the same plate (spacing, case, a hyphen, I as 1) -- no "
              "question, no plate check",
              (plate_questions(out), session().draft.plate_check))
    PDF_HTML.clear()
    await text(out, "confirm")
    check("plate_check" not in (last_filed() or {}) and len(PDF_HTML) == 1 and "Plate check" not in PDF_HTML[0],
          "...filed and printed without one", (last_filed() or {}).get("plate_check"))

    # Different: one question after the summary, the check on the draft.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    asked = plate_questions(out)
    check(len(asked) == 1 and asked[0][0] == ask and asked[0][1] == [tg.PLATE_YES, tg.PLATE_FIX]
          and all(re.fullmatch(r"pl:[0-9a-f]{8}:[yf]", data) and len(data.encode()) <= 64 for data in asked[0][2])
          and [data[-1] for data in asked[0][2]] == ["y", "f"],
          "the read WXY 1234, the typed TST 4321: one question -- 'Is TST 4321 right?' [Yes, it's right] [Fix the "
          "plate] -- its buttons a short token and the answer", asked)
    check(out.sent.index(ask) > out.sent.index(last_summary(out)) and not any("WXY" in said for said in out.sent),
          "...after the summary; the plate read is never shown in the chat", out.sent)
    check(session().draft.plate_check == {"plate": "TST 4321", "confirmed": False} and typed()[0] == "TST 4321",
          "...the draft carries the plate check, its plate still the typed one", session().draft.plate_check)
    sent = len(out.markups)
    await text(out, "the boot lid is dented")
    await photo(out)
    check(not plate_questions(out, sent) and session().draft.plate_check == {"plate": "TST 4321", "confirmed": False}
          and len(READS) == 3,
          "the same pair on later redrafts (words, a photo): not asked again; the check stays", plate_questions(out, sent))
    PDF_HTML.clear()
    await text(out, "confirm")
    filed = last_filed() or {}
    html = PDF_HTML[-1] if PDF_HTML else ""
    check(filed.get("plate_check") == {"plate": "TST 4321", "confirmed": False}
          and (filed.get("vehicle_info") or {}).get("plate_number") == "TST 4321",
          "...Confirm & save: filed with the plate check", filed.get("plate_check"))
    check(html.count("Plate check:") == 1 and line in html and confirmed.strip() not in html and "WXY" not in html
          and "wxy" not in html.lower(),
          "...its PDF (the one the chat's Get PDF sends): the one neutral line, never the plate read", len(html))
    check(renderer.plate_check_line(filed) == line, "...the same line from the case as filed (the website's renders)",
          renderer.plate_check_line(filed))

    # Yes: confirmed, no AI call; a second tap does nothing.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    reads = len(READS)
    await tap(out, yes)
    check(out.edits[-1] == (tg.PLATE_NOTED.format(plate="TST 4321"), None) and len(READS) == reads
          and session().draft.plate_check == {"plate": "TST 4321", "confirmed": True}
          and session().plate_check.asked_plate == "TST 4321",
          "Yes: the question becomes 'Noted: TST 4321 is right.' (the plate it asked about), the check confirmed, "
          "no AI call",
          (out.edits[-1:], session().draft.plate_check))
    edits_before = len(out.edits)
    await tap(out, yes)
    await tap(out, fix)
    check(out.toasts[-2:] == [tg.REMOVE_ANSWERED] * 2 and len(out.edits) == edits_before
          and not session().plate_check.fix_waiting and session().draft.plate_check["confirmed"] is True,
          "...a second tap, Yes or Fix: 'Already answered.', nothing changes", out.toasts)
    sent = len(out.markups)
    await text(out, "the boot lid is dented")
    check(not plate_questions(out, sent) and session().draft.plate_check == {"plate": "TST 4321", "confirmed": True},
          "...a redraft (the same plate given): still confirmed, not asked again", session().draft.plate_check)
    PDF_HTML.clear()
    await text(out, "confirm")
    html = PDF_HTML[-1] if PDF_HTML else ""
    check((last_filed() or {}).get("plate_check") == {"plate": "TST 4321", "confirmed": True}
          and html.count("Plate check:") == 1 and line + confirmed in html,
          "...filed confirmed; the PDF line adds '(reporter confirmed the plate given)'",
          (last_filed() or {}).get("plate_check"))
    await tap(out, yes)
    check(out.sent[-1] == tg.PLATE_STALE, "a tap on the question after the report was saved: out of date", out.sent[-1])

    # Fix the plate: the next message that is just a plate is the typed plate.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    check(out.edits[-1] == (tg.PLATE_TYPE_IT, None) and session().plate_check.fix_waiting,
          "Fix the plate: the question asks for the correct plate", out.edits[-1:])
    sent = len(out.markups)
    await text(out, "wxy1234")
    check(tg.PLATE_SET.format(plate="WXY 1234") in out.sent and typed()[0] == "WXY 1234"
          and session().vehicle_plate == "WXY 1234" and "vehicle_plate" in session().typed_pins
          and session().draft.plate_check is None and not plate_questions(out, sent),
          "...'wxy1234': taken as the typed plate (pinned, as a 'Vehicle Plate:' caption is); the redraft shows it, "
          "the read's own plate: no check, nothing asked", (typed(), session().draft.plate_check))
    await tap(out, yes)
    check(out.sent[-1] == tg.PLATE_STALE and session().draft.plate_check is None,
          "...the old question's Yes (the plate since changed): out of date, nothing changed", out.sent[-1])
    await text(out, "confirm")
    check(filed_typed()[0] == "WXY 1234" and "plate_check" not in (last_filed() or {}),
          "...filed with WXY 1234 and no plate check", last_filed())

    # Trial 20 Dec 2026: a plate typed in answer to Fix is the reporter's
    # answer -- never asked about again (it was: "Is TST 2222 right?").
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, first), = plate_questions(out)
    await tap(out, first[1])
    sent = len(out.markups)
    await text(out, "Vehicle Plate: TST 9999")
    check(typed()[0] == "TST 9999" and not plate_questions(out, sent)
          and session().draft.plate_check == {"plate": "TST 9999", "confirmed": True},
          "Fix, then 'Vehicle Plate: TST 9999' (still not the read): the reporter's answer -- no second question, "
          "the check confirmed", (typed(), plate_questions(out, sent), session().draft.plate_check))
    await tap(out, first[0])
    check(out.sent[-1] == tg.PLATE_STALE and session().draft.plate_check["confirmed"] is True,
          "...a tap on the older question: out of date, nothing changed", out.sent[-1])
    # A later plate given some other way (a caption) is asked about as any is.
    sent = len(out.markups)
    await photo(out, caption="Vehicle Plate: TST 8888")
    asked = plate_questions(out, sent)
    check(typed()[0] == "TST 8888" and len(asked) == 1 and asked[0][0] == tg.PLATE_ASK.format(plate="TST 8888")
          and asked[0][2] != first and session().draft.plate_check == {"plate": "TST 8888", "confirmed": False},
          "...then a caption 'Vehicle Plate: TST 8888' (still not the read): a new plate given some other way -- "
          "asked once, a new token, not confirmed", (typed(), asked, session().draft.plate_check))
    await tap(out, asked[0][2][0])
    check(session().draft.plate_check == {"plate": "TST 8888", "confirmed": True},
          "...the newer question's Yes confirms TST 8888", session().draft.plate_check)

    # Trial 20 Dec 2026, Case 2: Fix, then "should be TST 2222", the
    # redraft's read still WXY 1234: one redraft, no second question, and
    # the PDF line says the reporter confirmed the plate given.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    reads, sent, marks = len(READS), len(out.sent), len(out.markups)
    await text(out, "should be TST 2222")
    check(out.sent[sent] == tg.PLATE_SET.format(plate="TST 2222") and len(READS) == reads + 1
          and typed()[0] == "TST 2222" and session().ai_draft["vehicle_info"]["plate_number"] == "WXY 1234"
          and not plate_questions(out, marks) and not any(said.startswith(PLATE_ASKED) for said in out.sent[sent:])
          and session().draft.plate_check == {"plate": "TST 2222", "confirmed": True},
          "Fix, then 'should be TST 2222', the redraft still reading WXY 1234: 'Plate set to', one redraft, no "
          "second question -- the plate typed counts as confirmed", (out.sent[sent:], session().draft.plate_check))
    sent = len(out.markups)
    await text(out, "the boot lid is dented")
    check(not plate_questions(out, sent) and session().draft.plate_check == {"plate": "TST 2222", "confirmed": True},
          "...a later redraft: still no question, still confirmed", session().draft.plate_check)
    PDF_HTML.clear()
    await text(out, "confirm")
    html = PDF_HTML[-1] if PDF_HTML else ""
    check((last_filed() or {}).get("plate_check") == {"plate": "TST 2222", "confirmed": True}
          and html.count("Plate check:") == 1 and line + confirmed in html and "WXY" not in html,
          "...filed confirmed: the PDF line adds '(reporter confirmed the plate given)', never the plate read",
          (last_filed() or {}).get("plate_check"))
    # Review of #129 L3: Fix, then a photo captioned "Vehicle Plate: TST
    # 2222" -- the answer to Fix, as the plate typed is: no second question,
    # confirmed.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    reads, sent, marks = len(READS), len(out.sent), len(out.markups)
    await photo(out, caption="Vehicle Plate: TST 2222")
    check(typed()[0] == "TST 2222" and len(READS) == reads + 1
          and session().ai_draft["vehicle_info"]["plate_number"] == "WXY 1234"
          and not plate_questions(out, marks) and not any(said.startswith(PLATE_ASKED) for said in out.sent[sent:])
          and session().draft.plate_check == {"plate": "TST 2222", "confirmed": True}
          and not session().plate_check.fix_waiting,
          "Fix, then a photo captioned 'Vehicle Plate: TST 2222' (still not the read): the answer to Fix, as a typed "
          "plate is -- one redraft, no second question, confirmed (review of #129 L3)",
          (out.sent[sent:], session().draft.plate_check))
    # ...the redraft after the photo failing: the draft under review shows
    # TST 2222 already, so Confirm & save files it (review of #129 round 2
    # L2; the typed answer's review L1).
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    AI["fail"] = 5
    sent, marks = len(out.sent), len(out.markups)
    await photo(out, caption="Vehicle Plate: TST 2222")
    AI["fail"] = 0
    check(tg.DRAFT_FAILED in out.sent[sent:] and typed()[0] == "TST 2222" == session().vehicle_plate
          and not plate_questions(out, marks)
          and session().draft.plate_check == {"plate": "TST 2222", "confirmed": True},
          "Fix, then a photo captioned 'Vehicle Plate: TST 2222', the redraft failing: the draft under review shows "
          "TST 2222, its check by it, confirmed (review of #129 round 2 L2)",
          (out.sent[sent:], typed()[0], session().draft.plate_check))
    PDF_HTML.clear()
    await text(out, "confirm")
    check(filed_typed()[0] == "TST 2222" and (last_filed() or {}).get("plate_check") == {"plate": "TST 2222",
                                                                                      "confirmed": True}
          and line + confirmed in (PDF_HTML[-1] if PDF_HTML else ""),
          "...Confirm & save files TST 2222, with the line, confirmed -- never the old TST 4321", filed_typed())
    # ...not the third party's plate: asked about, as any plate given is.
    out = await first_draft(facts=True, plate="WXY 1234", third="WXY 5678", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    marks = len(out.markups)
    await photo(out, caption="Vehicle Plate: WXY 5678")
    check(session().plate_check.confirmed == set() and not session().plate_check.fix_waiting
          and len(plate_questions(out, marks)) == 1,
          "Fix, then a photo captioned with the third party's plate: not the answer -- asked about, not confirmed",
          (plate_questions(out, marks), session().draft.plate_check))
    # Fix, then the plate the photos show: no check, no line (as before).
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    marks = len(out.markups)
    await text(out, "should be WXY 1234")
    PDF_HTML.clear()
    await text(out, "confirm")
    check(filed_typed()[0] == "WXY 1234" and not plate_questions(out, marks) and "plate_check" not in (last_filed() or {})
          and "Plate check" not in (PDF_HTML[-1] if PDF_HTML else ""),
          "Fix, then 'should be WXY 1234' (the plate read): no question, filed with no plate check and no PDF line",
          (filed_typed()[0], (last_filed() or {}).get("plate_check")))
    # Trial 20 Dec 2026, Case 3: Fix, then words (the hint and a redraft),
    # then the plate: taken, the part kept, no second question.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    marks = len(out.markups)
    await text(out, "also the left wing mirror is broken")
    check(tg.PLATE_IF_FIX in out.sent and "Left Wing Mirror" in parts() and not plate_questions(out, marks)
          and session().plate_check.fix_waiting,
          "Fix, then 'also the left wing mirror is broken': the hint, the mirror added, no question", parts())
    await text(out, "TST 3333")
    check(typed()[0] == "TST 3333" and "Left Wing Mirror" in parts() and not plate_questions(out, marks)
          and session().draft.plate_check == {"plate": "TST 3333", "confirmed": True},
          "...then 'TST 3333': taken, the mirror kept, no second question, confirmed",
          (typed(), parts(), plate_questions(out, marks), session().draft.plate_check))
    # The plate and words in one message: the same.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    marks = len(out.markups)
    await text(out, "TST 9999, also the left wing mirror is broken")
    check(typed()[0] == "TST 9999" and "also the left wing mirror is broken" in READS[-1][2]
          and not plate_questions(out, marks) and session().draft.plate_check == {"plate": "TST 9999", "confirmed": True},
          "Fix, then 'TST 9999, also the left wing mirror is broken': the plate taken, the words with the AI, no "
          "second question, confirmed", (typed(), plate_questions(out, marks), session().draft.plate_check))

    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    reads, sent = len(READS), len(out.sent)
    await text(out, "is it TST 9999?")
    check(out.sent[sent] == tg.PLATE_IF_FIX and len(READS) == reads + 1 and "is it TST 9999?" in READS[-1][2]
          and session().plate_check.fix_waiting and typed()[0] == "TST 4321",
          "Fix, then a message without a plate given ('is it TST 9999?'): read as words, as always (review R2-M3), "
          "with '(If you meant to fix the plate, send just the plate.)'", out.sent[sent:])
    await text(out, "TST 9999")
    check(typed()[0] == "TST 9999" and tg.PLATE_SET.format(plate="TST 9999") in out.sent[sent:]
          and "is it TST 9999?" in READS[-1][2],
          "...then 'TST 9999': taken (and the words before still with the AI)", typed())
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    await text(out, "hmm let me check")
    sent = len(out.sent)
    await text(out, "the boot lid is dented")
    check(not session().plate_check.fix_waiting and typed()[0] == "TST 4321" and tg.PLATE_IF_FIX not in out.sent[sent:]
          and not any(said.startswith("Plate set to") for said in out.sent)
          and "the boot lid is dented" in READS[-1][2] and "hmm let me check" in READS[-1][2],
          "...a second message without one: words, no line again, the wait over -- and no words lost",
          (typed(), READS[-1][2]))
    # Review R2-M3: never a word lost.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    reads, sent = len(READS), len(out.sent)
    await text(out, "TST 9999, also the left wing mirror is broken")
    check(typed()[0] == "TST 9999" == session().vehicle_plate and len(READS) == reads + 1
          and "also the left wing mirror is broken" in READS[-1][2] and READS[-1][1].get("vehicle plate") == "TST 9999"
          and tg.PLATE_SET.format(plate="TST 9999") in out.sent[sent:],
          "Fix, then 'TST 9999, also the left wing mirror is broken': the plate set and the words with the AI, in one "
          "redraft; the plate typed wins", (typed(), READS[-1][2]))
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    await text(out, "Vehicle Plate: TST 9999\nWorkshop: Other Test Workshop")
    check(typed()[0] == "TST 9999" and "Workshop: Other Test Workshop" in READS[-1][2],
          "Fix, then a template with the plate and a workshop: the plate set, the rest read as any message is",
          (typed(), READS[-1][2]))
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    await text(out, "also the left wing mirror is broken")
    check("Left Wing Mirror" in parts() and out.sent.count(tg.PLATE_IF_FIX) == 1,
          "Fix, then 'also the left wing mirror is broken': read as words (the mirror added), with the line",
          parts())
    await text(out, "TST 9999")
    check(typed()[0] == "TST 9999" and "Left Wing Mirror" in parts()
          and "also the left wing mirror is broken" in READS[-1][2],
          "...then 'TST 9999': taken; the mirror kept, its words still with the AI", (typed(), parts()))
    # Review R2-L3: the plate given, typed again: its Yes, no AI call.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    reads, sent = len(READS), len(out.sent)
    await text(out, "TST 4321")
    check(len(READS) == reads and out.sent[sent:] == [tg.PLATE_NOTED_TYPED.format(plate="TST 4321")]
          and session().draft.plate_check == {"plate": "TST 4321", "confirmed": True}
          and not session().plate_check.fix_waiting,
          "Fix, then the plate given again ('TST 4321'): its Yes -- confirmed, no AI call", out.sent[sent:])
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    reads = len(READS)
    await text(out, "tst4321, also the left wing mirror is broken")
    check(len(READS) == reads + 1 and "left wing mirror" in READS[-1][2] and typed()[0] == "TST 4321"
          and session().draft.plate_check == {"plate": "TST 4321", "confirmed": True},
          "...with words too: confirmed, and the words redrafted", (typed(), session().draft.plate_check))
    # Review R2-M2: another vehicle's plate is never taken.
    for words in ("WXY 5678 hit us", "the car that hit me was WXY 5678"):
        out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
        (_, _, (yes, fix)), = plate_questions(out)
        await tap(out, fix)
        sent = len(out.sent)
        await text(out, words)
        check(typed()[0] == "TST 4321" == session().vehicle_plate and tg.PLATE_IF_FIX in out.sent[sent:]
              and not any(said.startswith("Plate set to") for said in out.sent[sent:]) and words in READS[-1][2],
              f"Fix, then {words!r}: not taken -- read as words, with the line", (typed(), out.sent[sent:sent + 2]))
    filed = filed_count()
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    await text(out, "ok")
    check(filed_count() == filed and out.sent[-1] == tg.PLATE_JUST_PLATE,
          "Fix, then 'ok': not a Confirm -- 'Please send just the plate ... or tap ✅ Confirm & save'", out.sent[-1])
    await text(out, "confirm")
    check(filed_count() == filed + 1 and (last_filed() or {}).get("plate_check") == {"plate": "TST 4321", "confirmed": False},
          "...'confirm' still files (with the check, not confirmed): never blocked", (last_filed() or {}).get("plate_check"))
    # M2: natural one-plate replies, the model giving back the plate it was
    # told (F4 off, as in production: AI["deaf_plate"]).
    for words in ("should be TST 9999", "correct plate TST 9999", "plat betul TST 9999", "tst-9999",
                  "TST 9999 not TST 4321"):
        out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
        (_, _, (yes, fix)), = plate_questions(out)
        await tap(out, fix)
        AI.update(plate=None, deaf_plate=True)
        sent = len(out.sent)
        await text(out, words)
        check(typed()[0] == "TST 9999" == session().vehicle_plate and not session().plate_check.fix_waiting
              and out.sent[sent] == tg.PLATE_SET.format(plate="TST 9999") and tg.PLATE_JUST_PLATE not in out.sent[sent:]
              and READS[-1][1].get("vehicle plate") == "TST 9999",
              f"Fix, then {words!r}, the model giving back the plate it was told: TST 9999 taken -- the redraft "
              "told it, and shows it", (typed(), out.sent[sent:sent + 1]))
    own = {"tst4321"}
    for words, want in (("TST 9999", "TST 9999"), ("tst9999", "TST 9999"), ("plate TST 9999 pls", "TST 9999"),
                        ("Vehicle Plate: tst 9999", "tst 9999"), ("SAB 1234 A", "SAB 1234 A"),
                        ("the plate is TST 9999 I think", "TST 9999"), ("should be TST 9999", "TST 9999"),
                        ("correct plate TST 9999", "TST 9999"), ("plat betul TST 9999", "TST 9999"),
                        ("tst-9999", "TST 9999"), ("TST 9999 not TST 4321", "TST 9999"),
                        ("TST 9999, also the left wing mirror is broken", "TST 9999"), ("plate salah, TST 9999", "TST 9999"),
                        ("Vehicle Plate: TST 9999\nWorkshop: Test Workshop", "TST 9999"),
                        ("TST 9999 or TST 9998", None), ("is it TST 9999?", None), ("not TST 9999", None),
                        ("bukan TST 9999", None), ("Vehicle Plate: -", None), ("Vehicle Plate: tak tahu", None),
                        ("the boot lid is dented", None), ("ok", None), ("", None), ("bay 3", None), ("tst 9999 a", None),
                        *((words, None) for words in NOT_OURS),
                        ("WXY 5678 hit us", None), ("the car that hit me was WXY 5678", None),
                        ("third party plate WXY 5678", None), ("nombor plat lori WXY 5678", None),
                        ("Honda HRV 2019", None), ("Proton X70", None), ("parked at B2", None)):
        check(flow.plate_typed(words, own) == want, f"after Fix, {words!r} is the typed plate {want!r}",
              flow.plate_typed(words, own))
    check(flow.plate_typed("WXY 5678", own, {"wxy5678"}) is None
          and flow.plate_typed("Vehicle Plate: WXY 5678", own, {"wxy5678"}) is None,
          "after Fix, the third party's plate (the draft's) is never the typed plate", flow.plate_typed("WXY 5678", own))
    for words, only in (("TST 9999", True), ("should be TST 9999", True), ("plat betul TST 9999", True),
                        ("Vehicle Plate: TST 9999", True), ("TST 9999, also the left wing mirror is broken", False),
                        ("the plate is TST 9999 I think", False), ("Vehicle Plate: TST 9999\nWorkshop: Test Workshop", False)):
        check(flow.plate_only(words, "TST 9999") is only,
              f"{words!r}: " + ("the plate only" if only else "words too, kept as words"), flow.plate_only(words, "TST 9999"))

    # Stale and forged taps.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    for data in ("pl:deadbeef:y", "pl:" + plate_questions(out)[0][2][0].split(":")[1] + ":x", "pl:"):
        await tap(out, data)
        check(out.sent[-1] == tg.PLATE_STALE and session().draft.plate_check["confirmed"] is False
              and session().plate_check.answer is None,
              f"a forged tap {data!r}: out of date, nothing changed", out.sent[-1])

    # A new read after a Yes (review M3): asked per plate given, so nothing new
    # to ask -- and the Yes still stands.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, first), = plate_questions(out)
    await tap(out, first[0])
    AI["plate"] = "WXY 1284"
    sent = len(out.markups)
    await text(out, "the boot lid is dented")
    check(not plate_questions(out, sent) and session().draft.plate_check == {"plate": "TST 4321", "confirmed": True},
          "Yes, then a read giving another plate (WXY 1284): not asked again, still confirmed",
          (plate_questions(out, sent), session().draft.plate_check))
    PDF_HTML.clear()
    await text(out, "confirm")
    check((last_filed() or {}).get("plate_check") == {"plate": "TST 4321", "confirmed": True}
          and line + confirmed in (PDF_HTML[-1] if PDF_HTML else ""),
          "...filed confirmed: the PDF keeps '(reporter confirmed the plate given)'", (last_filed() or {}).get("plate_check"))
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, first), = plate_questions(out)
    AI["plate"] = "WXY 1284"
    sent = len(out.markups)
    await text(out, "the boot lid is dented")
    check(not plate_questions(out, sent) and session().draft.plate_check == {"plate": "TST 4321", "confirmed": False},
          "...unanswered, then another misread: not asked again (the same plate given)", plate_questions(out, sent))
    await tap(out, first[0])
    check(session().draft.plate_check["confirmed"] is True,
          "...the first question's Yes still answers it (the same plate given)", session().draft.plate_check)

    # M1: a typed "yes" while the question is open is its Yes, never a Confirm.
    for words in ("yes", "Yes, it's right!", "betul", "ok."):
        out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
        (_, _, (yes, fix)), = plate_questions(out)
        filed, reads, sent = filed_count(), len(READS), len(out.sent)
        await text(out, words)
        check(filed_count() == filed and len(READS) == reads
              and out.sent[sent:] == [tg.PLATE_NOTED_TYPED.format(plate="TST 4321")]
              and session().draft.plate_check == {"plate": "TST 4321", "confirmed": True}
              and session().stage == state.Stage.AWAITING_CONFIRMATION,
              f"a typed {words!r} while the plate question is open: its Yes ('Noted: TST 4321 is right. Tap ✅ "
              "Confirm & save ...'), the report not filed, no AI call", out.sent[sent:])
    await tap(out, yes)
    check(out.toasts[-1] == tg.REMOVE_ANSWERED and session().draft.plate_check["confirmed"] is True,
          "...then a tap on the question: 'Already answered.'", out.toasts[-1:])
    await text(out, "yes")
    check(filed_count() == filed + 1 and (last_filed() or {}).get("plate_check") == {"plate": "TST 4321", "confirmed": True},
          "...a 'yes' once it is answered: a Confirm, as before -- filed, confirmed", (last_filed() or {}).get("plate_check"))
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    filed = filed_count()
    await text(out, "confirm")
    check(filed_count() == filed + 1 and (last_filed() or {}).get("plate_check") == {"plate": "TST 4321", "confirmed": False},
          "'confirm' while the question is open: files at once (never blocked), not confirmed", last_filed())
    out = await first_draft(facts=True, plate="TST 4321", shows=REAR)
    filed = filed_count()
    await text(out, "yes")
    check(filed_count() == filed + 1 and not plate_questions(out),
          "no plate question: a typed 'yes' files, as before", plate_questions(out))
    # Review R2-L4: a typed Yes edits the question in place, as the tap does.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    asked_id = out.ids[out.sent.index(ask)]
    await text(out, "yes")
    check(out.summary_edits[-1:] == [(asked_id, tg.PLATE_NOTED.format(plate="TST 4321"), None)],
          "a typed 'yes': the question edited in place -- its buttons gone, 'Noted: TST 4321 is right.'",
          out.summary_edits[-1:])

    # Review R2-M1: a typed yes is the plate's Yes only while the plate
    # question is the bot's latest -- never one meant for a newer question.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    AI["stubborn"] = True
    await text(out, "the boot lid is not damaged")
    check([q[0] for q in questions(out)] == [tg.REMOVE_ASK.format(part="Boot Lid")]
          and flow.plate_question_open(session()) and not session().plate_check.latest,
          "the plate question open, then 'the boot lid is not damaged' (a stubborn re-read): 'Take Boot Lid off the "
          "list?' after it", [q[0] for q in questions(out)])
    filed, reads, sent, shown = filed_count(), len(READS), len(out.sent), len(out.summary_edits)
    await text(out, "yes")
    check(out.sent[sent:] == [tg.PLATE_TAP_IT] and filed_count() == filed and len(READS) == reads
          and session().draft.plate_check == {"plate": "TST 4321", "confirmed": False} and "Boot Lid" in parts()
          and len(out.summary_edits) == shown and not session().plate_check.fix_waiting,
          "...then 'yes': not the plate's Yes (no false 'reporter confirmed'), nothing filed, nothing removed -- 'Tap "
          "Yes or Fix on the plate question, or tap ✅ Confirm & save.'", out.sent[sent:])
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, yes)
    check(session().draft.plate_check == {"plate": "TST 4321", "confirmed": True},
          "...the plate question's own Yes still answers it", session().draft.plate_check)
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    await text(out, "the boot lid is dented")
    check(not session().plate_check.latest and out.sent.index(ask) < len(out.sent) - 1
          and out.sent[-1].startswith("👤 Filing as"),
          "the plate question open, then words: a newer summary after it", out.sent[-1:])
    for words in ("ok", "betul", "Yes, it's right!"):
        filed, reads, sent = filed_count(), len(READS), len(out.sent)
        await text(out, words)
        check(out.sent[sent:] == [tg.PLATE_TAP_IT] and filed_count() == filed and len(READS) == reads
              and session().draft.plate_check == {"plate": "TST 4321", "confirmed": False},
              f"...then {words!r} (meant for the summary?): 'Tap Yes or Fix ...', not confirmed, not filed",
              out.sent[sent:])
    reads = len(READS)
    await text(out, "no")
    check(len(READS) == reads + 1 and READS[-1][2].endswith("no") and not session().plate_check.fix_waiting
          and session().draft.plate_check == {"plate": "TST 4321", "confirmed": False},
          "...then 'no': words, as always (not the plate's Fix: the question is not the latest)", READS[-1][2])
    await text(out, "confirm")
    check((last_filed() or {}).get("plate_check") == {"plate": "TST 4321", "confirmed": False},
          "...Confirm & save: filed, not confirmed", (last_filed() or {}).get("plate_check"))

    # Review R2-L2: a bare no while the question is the latest: its Fix.
    for words in ("no", "salah", "Wrong!", "tak"):
        out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
        asked_id = out.ids[out.sent.index(ask)]
        reads, sent = len(READS), len(out.sent)
        await text(out, words)
        check(out.sent[sent:] == [tg.PLATE_TYPE_IT] and len(READS) == reads and session().plate_check.fix_waiting
              and out.summary_edits[-1:] == [(asked_id, tg.PLATE_TYPE_IT, None)],
              f"a bare {words!r}, the plate question the latest: its Fix -- the question edited, the plate asked for, "
              "no AI call", out.sent[sent:])
    marks = len(out.markups)
    await text(out, "TST 9999")
    check(typed()[0] == "TST 9999" and not plate_questions(out, marks)
          and session().draft.plate_check == {"plate": "TST 9999", "confirmed": True},
          "...then 'TST 9999': taken, no second question, confirmed (trial 20 Dec 2026)",
          (typed(), session().draft.plate_check))

    # L1: "Plate set to" is true even if the redraft after it fails.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR)
    (_, _, (yes, fix)), = plate_questions(out)
    await tap(out, fix)
    AI["fail"] = 5
    sent = len(out.sent)
    await text(out, "TST 9999")
    AI["fail"] = 0
    check(out.sent[sent] == tg.PLATE_SET.format(plate="TST 9999") and tg.DRAFT_FAILED in out.sent[sent:]
          and typed()[0] == "TST 9999" == session().vehicle_plate
          and session().draft.plate_check == {"plate": "TST 9999", "confirmed": True},
          "Fix, then 'TST 9999', the redraft failing: the draft under review shows TST 9999 already, its check by it "
          "(confirmed: the reporter typed it in answer)", (out.sent[sent:], typed()[0], session().draft.plate_check))
    PDF_HTML.clear()
    await text(out, "confirm")
    check(filed_typed()[0] == "TST 9999" and (last_filed() or {}).get("plate_check") == {"plate": "TST 9999",
                                                                                      "confirmed": True}
          and line + confirmed in (PDF_HTML[-1] if PDF_HTML else ""),
          "...Confirm & save files TST 9999, with the line (the photos' plate differs), confirmed", filed_typed())

    # Which reads count (review of #128): not the plate the AI was told,
    # given back; not a plate the draft took from the reporter's words;
    # every other read.
    out = Outbox()
    state.reset_session(str(CHAT))
    AI.update(FRESH_AI, sev={}, facts=True, deaf_plate=True, shows=REAR)
    READS.clear()
    await photo(out, caption="rear damage")
    await photo(out)
    await photo(out)
    await text(out, TEMPLATE_REPLY)
    check(READS[-1][1].get("vehicle plate") == "TST 4321" and session().ai_draft["vehicle_info"]["plate_number"]
          == "TST 4321" and not session().plate_check.reads and session().draft.plate_check is None,
          "a first draft told the plate (a caption before the template), the AI giving it back: not counted",
          session().plate_check.reads)
    await photo(out, caption="Vehicle Plate: TST 9999")
    check(typed()[0] == "TST 9999" and session().ai_draft["vehicle_info"]["plate_number"] == "TST 9999"
          and not plate_questions(out) and session().draft.plate_check is None,
          "...then 'Vehicle Plate: TST 9999', given back too: nothing read off the photos differs -- never flagged on "
          "an echo", (typed(), session().draft.plate_check))
    out = Outbox()
    state.reset_session(str(CHAT))
    AI.update(FRESH_AI, sev={}, facts=True, deaf_plate=True, shows=REAR)
    READS.clear()
    await photo(out, caption="rear damage")
    await photo(out)
    await photo(out)
    await text(out, TEMPLATE_REPLY)
    AI.update(deaf_plate=False, plate="TST 4321")
    await photo(out, caption="Vehicle Plate: TST 9999")
    check(READS[-1][1].get("vehicle plate") == "TST 9999" and session().ai_draft["vehicle_info"]["plate_number"]
          == "TST 4321" and typed()[0] == "TST 9999" and not session().plate_check.reads
          and session().draft.plate_check is None and not plate_questions(out),
          "the same, the AI (told TST 9999) giving back the earlier plate given, TST 4321: not counted either "
          "(review R2-L1) -- nothing asked", (session().plate_check.reads, session().draft.plate_check))

    out = await first_draft(facts=True, plate="TST 4321", shows=REAR)
    check(session().plate_check.reads == {"tst4321"} and session().draft.plate_check is None,
          "the typed plate the photos show (TST 4321): counted, no check", session().plate_check.reads)
    AI.update(plate=None, deaf_plate=True)
    PDF_HTML.clear()
    await photo(out, caption="Vehicle Plate: TST 9999")
    asked = plate_questions(out)
    check(typed()[0] == "TST 9999" and len(asked) == 1 and asked[0][0] == tg.PLATE_ASK.format(plate="TST 9999")
          and session().draft.plate_check == {"plate": "TST 9999", "confirmed": False},
          "...then 'Vehicle Plate: TST 9999' (review P3: the true plate, then another): asked once, the check on",
          (typed(), asked))
    await text(out, "confirm")
    check((last_filed() or {}).get("plate_check") == {"plate": "TST 9999", "confirmed": False}
          and line in (PDF_HTML[-1] if PDF_HTML else "") and "4321" not in (PDF_HTML[-1] if PDF_HTML else ""),
          "...filed with the line, never the plate read", (last_filed() or {}).get("plate_check"))
    with switches(telegram_plate_check="on", telegram_plate_from_words="on"):
        out = await first_draft(facts=True, plate="TST 4321", shows=REAR)
        AI.update(plate=None, deaf_plate=True)
        await text(out, "plate salah, TST 9999")
        check(typed()[0] == "TST 9999" and session().ai_draft["vehicle_info"]["plate_number"] == "TST 4321"
              and len(plate_questions(out)) == 1 and session().draft.plate_check == {"plate": "TST 9999",
                                                                                     "confirmed": False},
              "F4 on, 'plate salah, TST 9999', the AI giving back TST 4321 it was told: the echo not counted, the "
              "first draft's read is -- asked once", (typed(), session().draft.plate_check))

    out = await first_draft(facts=True, plate="TST 4321", shows=REAR)
    AI["plate"] = None
    await text(out, "the plate is actually TST 9999")
    check(typed()[0] == "TST 9999" and session().ai_draft["vehicle_info"]["plate_number"] == "TST 9999"
          and session().plate_check.reads == {"tst4321"} and len(plate_questions(out)) == 1,
          "the AI picking TST 9999 out of the reporter's words: not counted (the first draft's TST 4321 is: asked)",
          (typed(), session().plate_check.reads))
    sent = len(out.markups)
    await photo(out, caption="Vehicle Plate: TST 4321")
    check(typed()[0] == "TST 4321" and session().draft.plate_check is None and not plate_questions(out, sent),
          "...back to TST 4321: no check (TST 9999 came from the words, never off the photos)",
          (typed(), session().draft.plate_check))

    template = TEMPLATE_REPLY.replace("Vehicle Plate: TST 4321", "Vehicle Plate: TST 4312")
    for how in ("Fix", "caption"):
        out = await first_draft(facts=True, plate="TST 4321", shows=REAR, template=template)
        (question, _, (yes, fix)), = plate_questions(out)
        if how == "Fix":
            await tap(out, fix)
            await text(out, "TST 4321")
        else:
            await photo(out, caption="Vehicle Plate: TST 4321")
        PDF_HTML.clear()
        await text(out, "confirm")
        check(question == tg.PLATE_ASK.format(plate="TST 4312") and filed_typed()[0] == "TST 4321"
              and "plate_check" not in (last_filed() or {}) and "Plate check" not in (PDF_HTML[-1] if PDF_HTML else ""),
              f"a typo (TST 4312, the photos TST 4321) fixed by {how}: asked once, then no check, no line",
              (question, filed_typed()[0], (last_filed() or {}).get("plate_check")))

    # The third party's plate read as the car's: the same neutral question.
    out = await first_draft(facts=True, plate="WXY 5678", third="WXY 5678", shows=REAR)
    asked = plate_questions(out)
    check(len(asked) == 1 and asked[0][0] == ask
          and not re.search(r"third|fraud|wrong|WXY", " ".join(out.sent[-1:]), re.IGNORECASE),
          "the read is the third party's plate too: one neutral question, nothing else said", asked)

    # No plate typed: the draft shows the AI's -- nothing to check.
    out = await first_draft(facts=True, plate="WXY 1234", shows=REAR,
                            template=TEMPLATE_REPLY.replace("Vehicle Plate: TST 4321\n", ""))
    check(typed()[0] == "WXY 1234" and not plate_questions(out) and session().draft.plate_check is None,
          "no plate typed (the draft shows the plate read): nothing asked, no check", typed())

    # A question that can't be sent: the draft and its check stand.
    out = Outbox()
    out.fail_prefix = PLATE_ASKED
    state.reset_session(str(CHAT))
    AI.update(FRESH_AI, sev={}, facts=True, plate="WXY 1234", shows=REAR)
    for _ in range(3):
        await photo(out)
    await text(out, TEMPLATE_REPLY)
    check(session().draft is not None and session().draft.plate_check == {"plate": "TST 4321", "confirmed": False}
          and last_summary(out), "a question that can't be sent: the draft is shown and keeps its check",
          session().draft.plate_check)

    # F5 on or off: one plate line in the PDF.
    for f5 in ("on", "off"):
        with switches(telegram_plate_check="on", telegram_story_clean=f5):
            out = await first_draft(facts=True, plate="WXY 1234", story=STORY, shows=REAR)
            PDF_HTML.clear()
            await text(out, "confirm")
            html = PDF_HTML[-1] if PDF_HTML else ""
            check(html.count("Plate check:") == 1 and html.count("Please verify") == 1 and "WXY" not in html
                  and (last_filed() or {}).get("description") == (CLEAN_STORY if f5 == "on" else STORY),
                  f"F5 {f5}: one plate line in the PDF, never the plate read (the story is filed "
                  + ("cleaned" if f5 == "on" else "as the AI wrote it") + ", not printed)",
                  (html.count("Plate check:"), (last_filed() or {}).get("description")))


def car_line(out: Outbox) -> str:
    """The summary's car line as the chat shows it now."""
    return next((line for line in shown_summary(out).splitlines() if line.startswith("\N{AUTOMOBILE}")), "")


async def check_car_kept_on_redraft() -> None:
    print("31. the car's model the first read gave stays when a side correction's re-read leaves it out "
          "(staging, 2026-12-19)")
    out = await first_draft(car={"make": "Honda", "model": "HR-V", "body_type": "SUV", "color": "White"})
    v = session().draft.vehicle_info
    check((v.make, v.model) == ("Honda", "HR-V") and "Honda HR-V (SUV)" in car_line(out),
          "first draft: the make and model the photos show, in the car line", car_line(out))
    AI["car"] = {"make": "Honda", "body_type": "SUV"}  # the re-read leaves the model and colour out
    await text(out, "wrong side, the damage is on the other side. it's the RIGHT side")
    v = session().draft.vehicle_info
    check((v.make, v.model, v.color) == ("Honda", "HR-V", "White"),
          "the side correction's redraft keeps the model and colour the re-read left out", (v.make, v.model, v.color))
    check("Honda HR-V (SUV)" in car_line(out), "...and the chat's car line has the model (not 'Honda (SUV)')",
          car_line(out))
    check((session().ai_draft.get("vehicle_info") or {}).get("model") == "HR-V",
          "...as the AI's own reading (the earlier read's), not a person's", session().ai_draft.get("vehicle_info"))
    await text(out, "the model is wrong")
    v = session().draft.vehicle_info
    check(v.make == "Honda" and v.model is None and v.color is None,
          "'the model is wrong', the re-read giving no model: nothing of the earlier read put back (PR #127 "
          "review)", (v.make, v.model, v.color))
    await text(out, "confirm")
    filed = (last_filed() or {}).get("vehicle_info") or {}
    check(filed.get("make") == "Honda" and not filed.get("model") and not filed.get("color"),
          "...and filed so", filed)
    out = await first_draft(car={"make": "Honda", "model": "HR-V", "body_type": "SUV", "color": "White"})
    AI["car"] = {"make": "Honda", "body_type": "SUV"}
    await tap(out, "body_Sedan")
    check(session().draft.vehicle_info.model is None and "Honda (Sedan)" in car_line(out),
          "the Sedan car-type tap, the re-read giving no model: 'Honda (Sedan)', the HR-V's SUV not put back "
          "(review M1)", car_line(out))
    await text(out, "wrong side, it's the RIGHT side")
    check(session().draft.vehicle_info.model is None and "Honda (Sedan)" in car_line(out),
          "...and after a side correction too", car_line(out))
    out = await first_draft(car={"make": "Honda", "model": "HR-V", "body_type": "SUV"})
    AI["car"] = {"make": "Honda", "body_type": "SUV"}
    await text(out, "this isn't my car, it's the other party's")
    check(session().draft.vehicle_info.model is None and "HR-V" not in car_line(out),
          "'this isn't my car', the re-read giving no model: the disowned car's model not put back (review M2)",
          car_line(out))
    out = await first_draft(car={"make": "Honda", "model": "HR-V", "body_type": "SUV"})
    AI["car"] = {"make": "Honda", "body_type": "SUV"}
    await text(out, "wrong side, it's the RIGHT side")
    await text(out, "confirm")
    filed = (last_filed() or {}).get("vehicle_info") or {}
    check((filed.get("make"), filed.get("model")) == ("Honda", "HR-V"), "a side correction, then Confirm: the model "
          "is filed", filed)


CUT_NOTE = "I can only ask about 3 parts at a time. Send the rest again after these."
FIVE = {1: ["Rear Bumper", "Boot Lid"], 2: ["Parking Sensor", "Bonnet"], 3: ["Left Tail Lamp"]}


def notes(out: Outbox, since: int = 0) -> list[str]:
    """The cut notes sent after the first `since` messages."""
    return [said for said in out.sent[since:] if said == CUT_NOTE]


async def check_asks_cut_notice() -> None:
    print("33. (small batch 11, R5-L1) more parts asked about than the 3 questions hold: the same 3 questions, "
          "then a note to send the rest again")
    check(tg.ASKS_CUT.format(count=flow.MAX_REMOVAL_ASKS) == CUT_NOTE, "the note, in plain words",
          tg.ASKS_CUT.format(count=flow.MAX_REMOVAL_ASKS))

    # 4 parts said out: the 3 questions master asks, then the note, once, last.
    out = await first_draft(shows=FIVE, stubborn=True)
    sent, said = len(out.markups), len(out.sent)
    await text(out, "the rear bumper is not damaged. the boot lid is not damaged. the parking sensor is not damaged. "
                    "the bonnet is not damaged")
    asked = [q for q, _, _ in questions(out, sent)]
    check(asked == ["Take Rear Bumper off the list?", "Take Boot Lid off the list?", "Take Parking Sensor off the list?"]
          and not returns(out, sent) and len(parts()) == 5,
          "4 parts said out: the same 3 questions, in the list's order, nothing off yet", (asked, parts()))
    check(notes(out, said) == [CUT_NOTE] and out.sent[-1] == CUT_NOTE and session().asks_cut,
          "...then the note, once, after the last question", out.sent[said:])
    check(out.markups[-1] == (CUT_NOTE, None), "...plain text, no buttons", out.markups[-1:])

    # Exactly 3 said out: all asked, no note.
    out = await first_draft(shows=FIVE, stubborn=True)
    sent, said = len(out.markups), len(out.sent)
    await text(out, "the rear bumper is not damaged. the boot lid is not damaged. the parking sensor is not damaged")
    check(len(questions(out, sent)) == 3 and not notes(out, said) and not session().asks_cut,
          "3 parts said out: 3 questions, no note", out.sent[said:])
    # The next redraft asks about one: no note again.
    sent, said = len(out.markups), len(out.sent)
    await text(out, "the left tail lamp is not damaged")
    check([q for q, _, _ in questions(out, sent)] == ["Take Left Tail Lamp off the list?"] and not notes(out, said)
          and not session().asks_cut, "...then 1 said out: 1 question, no note", out.sent[said:])

    # After a cut round, a smaller one: the note isn't repeated.
    out = await first_draft(shows=FIVE, stubborn=True)
    await text(out, "the rear bumper is not damaged. the boot lid is not damaged. the parking sensor is not damaged. "
                    "the bonnet is not damaged")
    sent, said = len(out.markups), len(out.sent)
    await text(out, "the bonnet is not damaged")
    check([q for q, _, _ in questions(out, sent)] == ["Take Bonnet off the list?"] and not notes(out, said)
          and not session().asks_cut, "a cut round, then 'the bonnet is not damaged': 1 question, no note",
          out.sent[said:])

    # Take-off questions leave room for one put-back question: two parts a
    # tap took off, both put back -- 2 Take, the first Put back, the note.
    out = await first_draft(shows=FIVE, stubborn=True)
    sent = len(out.markups)
    await text(out, "the rear bumper and boot lid are not damaged")
    for q in questions(out, sent):
        await tap(out, q[2][0])
    check(parts() == ["Parking Sensor", "Bonnet", "Left Tail Lamp"] and set(session().removed_by_tap)
          == {"Rear Bumper", "Boot Lid"}, "the rear bumper and boot lid taken off by a tap", parts())
    sent, said = len(out.markups), len(out.sent)
    await text(out, "the parking sensor is not damaged\nthe bonnet is not damaged\nput back the rear bumper\n"
                    "put back the boot lid")
    asked = [q for q, _, _ in questions(out, sent)]
    back = [q for q, _, _ in returns(out, sent)]
    check(asked == ["Take Parking Sensor off the list?", "Take Bonnet off the list?"]
          and back == ["Put Rear Bumper back on the list?"],
          "2 said out, 2 put back: 2 Take questions and the first Put back (as before)", (asked, back))
    check(notes(out, said) == [CUT_NOTE] and out.sent[-1] == CUT_NOTE and session().asks_cut,
          "...then the note: the boot lid is left to send again", out.sent[said:])
    # One put back with room for it: no note.
    out = await first_draft(shows=FIVE, stubborn=True)
    sent = len(out.markups)
    await text(out, "the rear bumper is not damaged")
    for q in questions(out, sent):
        await tap(out, q[2][0])
    sent, said = len(out.markups), len(out.sent)
    await text(out, "the parking sensor is not damaged\nput back the rear bumper")
    check([q for q, _, _ in questions(out, sent)] == ["Take Parking Sensor off the list?"]
          and [q for q, _, _ in returns(out, sent)] == ["Put Rear Bumper back on the list?"] and not notes(out, said),
          "1 said out, 1 put back: both asked, no note", out.sent[said:])

    # A note that can't be sent: the questions stand, the draft is kept.
    out = await first_draft(shows=FIVE, stubborn=True)
    out.fail_prefix = "I can only"
    sent, said = len(out.markups), len(out.sent)
    await text(out, "the rear bumper is not damaged. the boot lid is not damaged. the parking sensor is not damaged. "
                    "the bonnet is not damaged")
    out.fail_prefix = None
    check(len(questions(out, sent)) == 3 and not notes(out, said) and len(parts()) == 5
          and session().stage == state.Stage.AWAITING_CONFIRMATION,
          "the note fails to send: the 3 questions stand and the draft is under review", out.sent[said:])


def make_person() -> None:
    db = SessionLocal()
    try:
        user = User(email="redraft.tester@example.com", username="redrafttester", name="Redraft Tester",
                    role="user", password_hash="!", ai_company_key_allowed=True)
        db.add(user)
        db.flush()
        db.add(ChatLink(channel="telegram", external_id=str(CHAT), user_id=user.id, linked_at=utc_now()))
        db.commit()
    finally:
        db.close()


async def run_all() -> None:
    with mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6), \
            mock.patch.object(tg, "QUIET_RETRY_SECONDS", 0), mock.patch.object(flow, "draft_report", fake_gemini), \
            mock.patch.object(tg, "render_pdf", fake_render_pdf):
        await check_correction_then_photos()
        await check_plain_album()
        await check_damage_edits_stick()
        await check_failed_redraft()
        await check_correction_keeps_list()
        await check_typed_details_win()
        await check_new_photo_parts()
        await check_added_severity()
        await check_removals_stick()
        await check_caption_order()
        await check_caption_keeps_story()
        await check_caption_pins_its_fields()
        await check_other_side()
        await check_removal_needs_words()
        await check_unlisted_one_word_apart()
        await check_level_set()
        await check_caption_fix_survives()
        await check_gone_parts_not_readded()
        await check_both_sides_and_plurals()
        await check_caption_alone_keeps_details()
        await check_ai_drop_not_blocked()
        await check_hyphenated_part_names()
        await check_typed_details_field_by_field()
        await check_words_take_parts_out()
        await check_photos_alone_carry_over()
        await check_plate_from_words()
        await check_story_cleaned()
        await check_keep_unnamed_parts()
        await check_switches_off()
        await check_car_kept_on_redraft()
        await check_plate_check()
        await check_asks_cut_notice()


def main() -> int:
    init_db()
    make_person()
    logging.getLogger("app").setLevel(logging.CRITICAL)  # the failing AI's ERROR is expected in 5
    assert re.match(r"^P\d\d$", tg.photo_label(3)) and tg.photo_label(3) == "P04", tg.photo_label(3)
    asyncio.run(run_all())
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL TELEGRAM REDRAFT-PHOTO CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
