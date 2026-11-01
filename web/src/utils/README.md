# utils

## Overview
Pure, side-effect-free helpers shared by components and pages: content length counting and the Chinese UI copy layer that maps backend identifiers and errors to display text.

## Interface
- `contentCount.ts` — `countContentUnits(text, contentLanguage?): ContentUnitCount` where `ContentUnitCount = { value: number; unit: 'words' | 'characters' }`. Languages starting with `en` count words (Unicode letters/digits with inner `'`, `’`, `-`); everything else (default `zh-CN`) counts non-whitespace characters. Used by `components/editor/ChapterEditor.tsx`.
- `uiText.ts` — label lookups with graceful fallback, grouped by area:
  - Project/profile: `contentLanguageLabel`, `contentUnitLabel`, `targetMarketLabel`, `publicationFormatLabel`, `audienceRatingLabel`, `genreLabel`, `storyTagLabel`, `writingRuleLabel`, `contentWarningLabel`, `governanceModeLabel`, `interactionModeLabel`, `writingProfileLabel`, `writingProfileDescription`.
  - Agent/plan/volume: `agentStageLabel`, `sessionStatusLabel`, `planStatusLabel`, `volumeStatusLabel`, `keyResultStatusLabel`, `planActionLabel`, `divergenceLevelLabel`, `arcTypeLabel`, `beatTypeLabel`, `targetStateKeyLabel`, `targetStateValueLabel`, `planReasonLabel`, `alignmentEvidenceLabel`.
  - World/memory: `factTypeLabel`, `riskTierLabel`, `searchModeLabel`, `memorySettingLabel`.
  - Reference blueprint: `referenceRoleLabel`, `characterSlotLabel`, `polarityLabel`, `turningPointLabel`, `blueprintStatusLabel`, `blueprintStageLabel`, `openingHookLabel`, `endingHookLabel`.
  - Text sanitizers: `systemCopyText(value, fallback?)`, `memoryWarningText(value)`, `userFacingError(error, fallback)`.
- `contentCount.test.ts`, `uiText.test.ts` — vitest specs; not part of the public surface.

## Invariants
- Unknown identifiers never throw: lookups return a fallback label; free-form Chinese display names are accepted by `writingProfileLabel` and `genreLabel`.
- `userFacingError` maps `ApiError` status codes to fixed Chinese messages (401/403 permission, 404 unavailable, 422 bad submission, 429 too frequent, 5xx service down; 409 uses the caller's fallback) and network failures to a connectivity message. A raw error message is surfaced only if it contains Chinese and no route text, snake_case identifier or English letters; otherwise the caller's fallback is returned. UI code should show backend failures through this function rather than `error.message`.
- The label tables inside `uiText.ts` are internal (not exported); new backend enum values must be added there to be localized.

## Side Effects
- None. `uiText.ts` imports `ApiError` from `../api/client` only for `instanceof` checks.

## Verification
- Run: `cd web && npx vitest run src/utils`
- Full gate: `cd web && npm run check`
