# Sources already judged

One file per source that `/worth-adopting` judged against this repo. Each `<date>-<slug>.md`
holds one table row; `skills/worth-adopting/scripts/wa_ledger.py` reads and writes them
(`find`, `row`, `add-row`, `note`). Search before you judge a source, an author or a tool
again. A PARK names the condition that re-opens it.

Row cells: | Date | Source | Author | URL | Verdicts (ADOPT / TRIAL / PARK / DROP) | Largest item | Report | Owner's decision | Result |

**Owner's decision** is one of: built `<date>` (`path`) · planned (`plan name`) · declined ·
none needed · open. **Result** is what the measurement in the report showed, or `due <date>`,
`no measurement defined`, `none needed`, or `open`.

## Owner overrides

`overrides/<date>-<slug>.md` holds one line each time the owner changes a verdict, a rank, or
the reach of a proposal. Keep the owner's own words. Step 5 reads the lines that are not
marked `absorbed`.

Format: `- <date> · <source> · the run said: <…> · the owner said: "<…>"`
