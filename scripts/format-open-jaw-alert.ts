/**
 * Print a message body for 開口機票 rows that pass the page rules
 * (src/lib/openJaw.ts: >= 35% and >= HK$1,500 below the Hong Kong round trip).
 *
 * This does not send Telegram, does not read a bot token, and does not
 * touch the hourly deals alert. A later NAS/Mac job can run it after
 * the ITA report is written:
 *
 *   node --experimental-strip-types scripts/format-open-jaw-alert.ts /path/to/latest.json
 *
 * No output means nothing met the threshold.
 */

import { readFileSync } from 'node:fs';
import { formatOpenJawAlertBody, selectExtremeOpenJawDeals } from '../src/lib/openJaw.ts';

const file = process.argv[2];
if (!file) {
  console.error('usage: node --experimental-strip-types scripts/format-open-jaw-alert.ts <latest.json>');
  process.exit(2);
}

const report = JSON.parse(readFileSync(file, 'utf8')) as unknown;
const body = formatOpenJawAlertBody(selectExtremeOpenJawDeals(report));
if (body) process.stdout.write(body);
