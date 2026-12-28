// What Settings search shows of its ranked results (fork).

import { HARNESS_CARD_ENTRIES, harnessOfSettingsEntry } from "./catalog/harnesses";
import type { SettingsEntry } from "./catalog/types";
import type { SettingsSearchResult, SettingsSearchTarget } from "./settingsSearchIndex";

const CARD_IDS: ReadonlySet<string> = new Set(HARNESS_CARD_ENTRIES.entries.map(({ id }) => id));
const HARNESS_PAGES = "/settings/harnesses/";
const DETAIL_PAGE_ID = /^harness-.+-detail$/;

/** A harness's own card, found by its name. */
function isNamedCard({ target, labelRanges }: SettingsSearchResult): boolean {
  return target.part === undefined && CARD_IDS.has(target.key) && labelRanges.length > 0;
}

/** The harness a row is for; a fork or ACP harness's pages name theirs only in the path. */
function harnessOf(entry: SettingsEntry): string | undefined {
  const page = entry.path?.startsWith(HARNESS_PAGES)
    ? decodeURIComponent(entry.path.slice(HARNESS_PAGES.length).split("/")[0]!)
    : undefined;
  return harnessOfSettingsEntry(entry) ?? page;
}

/** A named harness's card, ahead of that harness's other rows and behind everything else. */
function cardsFirst(results: SettingsSearchResult[]): SettingsSearchResult[] {
  const cards = new Map(
    results.filter(isNamedCard).map((card) => [harnessOf(card.target.entry), card]),
  );
  const ordered = new Set<SettingsSearchResult>();
  for (const result of results) {
    const card = cards.get(harnessOf(result.target.entry));
    if (card) ordered.add(card);
    ordered.add(result);
  }
  return [...ordered];
}

/** A harness page's tab bar, called "… view": a title that does not say what it opens. */
function isTabBar({ target }: SettingsSearchResult): boolean {
  return target.part === "tab" && DETAIL_PAGE_ID.test(target.entry.id);
}

/**
 * A dialog's control would name its subject twice, "Manage ACP agents · ACP agents · …", which
 * pushes the section off a phone's screen.
 */
function subjectOnce(result: SettingsSearchResult): SettingsSearchResult {
  const { target, placeRanges } = result;
  const [opener = "", subject] = target.place.split(" · ");
  if (subject !== target.entry.label || !opener.includes(subject)) return result;
  const from = `${opener} · `.length;
  const length = `${subject} · `.length;
  return {
    ...result,
    target: { ...target, place: target.place.slice(0, from) + target.place.slice(from + length) },
    // The marks behind the dropped name move up with their text.
    placeRanges: placeRanges.flatMap(({ start, end }) => {
      if (end <= from) return [{ start, end }];
      return start >= from + length ? [{ start: start - length, end: end - length }] : [];
    }),
  };
}

/**
 * A harness's card comes before its other rows. A title is not listed again in the same place,
 * or in the place that carries the title: a card's link and its harness's page.
 */
export function forkSearchResults(results: SettingsSearchResult[]): SettingsSearchResult[] {
  const listed: SettingsSearchTarget[] = [];
  const shown = results.filter((result) => !isTabBar(result));
  const once = cardsFirst(shown).filter(({ target }) => {
    const repeated = listed.some(
      (other) =>
        other.label === target.label &&
        (other.place === target.place || target.place.startsWith(`${target.label} · `)),
    );
    if (!repeated) listed.push(target);
    return !repeated;
  });
  return once.map(subjectOnce);
}
