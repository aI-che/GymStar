// One number format for every island (docs/15 §2: consistent money and date formats).
const LOCALE = "en-GB";
const int = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 0 });
const money = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const pct = new Intl.NumberFormat(LOCALE, { style: "percent", maximumFractionDigits: 1 });

export const formatInt = (v) => int.format(Number(v) || 0);
export const formatMoney = (v) => money.format(Number(v) || 0);
export const formatPercent = (v) => pct.format(Number(v) || 0);
