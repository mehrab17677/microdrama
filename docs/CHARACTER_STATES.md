# Visible character states

Config `character_states` (off by default). Idea from StateWeaver (CC BY-NC 4.0: the idea only, no code): a character who is hurt, soaked or carrying a
folder in one scene must still look that way in the next shots, and must not look that way before it happened.

- **What a state is:** something a camera can see that changes over the story: an injury or bruise, dirt or blood, wet or torn clothes, a prop a character
  keeps carrying, a changed hairstyle. Moods, knowledge, relationships and outfits are not states (outfits have their own plan).
- **Who writes them:** after the scripts and the outfit assignment, the writer lists the states (`llm_character_state`, step `character_states`; again as
  `character_states_final` after Gate 2c when a script was edited by hand). Each has a character, a code (S01...), a kind, a description of what the camera
  sees (at most 25 words), whether it changes the face, and a start and end scene (inclusive; no end = to the end of the series). Validation: real
  characters and scenes, end not before start, at most 6 per character, no quoted text. Stored in `character_states`; shown on the Gate 2c script page.
- **Where they go:** when a shot list is stored, each shot gets the states visible in its scene (`spec.states`). The director sees them per scene; the keyframe
  prompt adds "and shows: ..." per person; the video prompt adds "Visible on the characters (keep it)"; the keyframe cache key includes the state codes (a
  bandaged hand never reuses a keyframe drawn without it). A state with `affects_face` lowers the keyframe face check by `face_match_state_margin` (0.05).
- **Not done:** no separate image is drawn per state (the prompt carries it), and the QA checks do not test states (the QA model is being replaced).
