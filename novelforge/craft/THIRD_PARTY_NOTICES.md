# Third-party notices: AI-tone rules

The AI-tone detector (`ai_tone.py`, `ai_tone_zh.py`, `ai_tone_en.py`, `_ai_tone_en_phrases.py`) and the
English prose rules in the drafting prompts (`PROSE_RULES_EN` in
`novelforge/skills/chapter_draft_skill.py`) contain material adapted from the projects below.
Chinese and English rules are separate and come from different sources.

| zi file | source | license | what was taken | changes |
|---|---|---|---|---|
| `ai_tone_zh.py` | [zenstory-ai/oh-story-claudecode](https://github.com/zenstory-ai/oh-story-claudecode) `skills/story-deslop/scripts/check-ai-patterns.js`, `check-degeneration.js` | MIT | regex rules, dual count/density thresholds, quote masking, degeneration and meta-leak checks | ported to Python; the `em-dash` rule and punctuation normalisation dropped; findings reshaped for zi |
| `_ai_tone_en_phrases.py`, `ai_tone_en.py` (`en.stock_phrase`) | [sam-paech/antislop-sampler](https://github.com/sam-paech/antislop-sampler) `slop_phrases_2025-04-07.json` | Apache-2.0 | over-represented phrases in LLM fiction | **modified**: filtered and pronoun-normalised, counts dropped, used for density counting instead of sampling |
| `ai_tone_en.py`, `PROSE_RULES_EN` | [Nanako0129/sepia](https://github.com/Nanako0129/sepia) `skills/sepia/references/style-pass.md`, `narrative-pass.md`, `rubric.md` | MIT | fiction slop list, abstract-noun template, emotion and setting guidance, "aim at the human band" calibration | re-expressed as regexes and short prompt rules |
| `ai_tone_en.py`, `PROSE_RULES_EN` | [blader/humanizer](https://github.com/blader/humanizer) `SKILL.md` | MIT | "not X but Y", meaning-naming closers, "When not to act" | re-expressed as regexes and short prompt rules |

The full Apache License 2.0 text is in [`licenses/Apache-2.0.txt`](licenses/Apache-2.0.txt).
antislop-sampler ships no `NOTICE` file.

## MIT license texts

### oh-story-claudecode

```
MIT License

Copyright (c) 2025-2026 oh-story-claudecode

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### sepia

```
MIT License

Copyright (c) 2026 Nanako Tsai

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### humanizer

```
MIT License

Copyright (c) 2025 Siqi Chen

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
