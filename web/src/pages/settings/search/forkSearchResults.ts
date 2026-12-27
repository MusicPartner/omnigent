// What Settings search shows of its ranked results (fork).

import { HARNESS_CARD_ENTRIES } from "./catalog/harnesses";
import type { SettingsSearchResult, SettingsSearchTarget } from "./settingsSearchIndex";

const CARD_IDS: ReadonlySet<string> = new Set(HARNESS_CARD_ENTRIES.entries.map(({ id }) => id));

/** A harness's own card, found by its name. */
function isNamedCard({ target, labelRanges }: SettingsSearchResult): boolean {
  return target.part === undefined && CARD_IDS.has(target.key) && labelRanges.length > 0;
}

/**
 * The card of every harness the query names comes first, so one harness's rows don't push the
 * others out of the list. A title is not listed again in the same place, or in the place that
 * carries the title: a card's link and its harness's page.
 */
export function forkSearchResults(results: SettingsSearchResult[]): SettingsSearchResult[] {
  const listed: SettingsSearchTarget[] = [];
  return [
    ...results.filter(isNamedCard),
    ...results.filter((result) => !isNamedCard(result)),
  ].filter(({ target }) => {
    const repeated = listed.some(
      (other) =>
        other.label === target.label &&
        (other.place === target.place || target.place.startsWith(`${target.label} · `)),
    );
    if (!repeated) listed.push(target);
    return !repeated;
  });
}
