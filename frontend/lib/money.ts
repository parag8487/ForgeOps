// SPDX-License-Identifier: Apache-2.0

/** US dollars, the currency AWS lists its prices in. A price for a single unit can be a small part of a cent. */
export function dollars(amount: number): string {
  const digits = amount !== 0 && Math.abs(amount) < 0.1 ? 4 : 2;
  return `${amount < 0 ? "-" : ""}$${Math.abs(amount).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: digits,
  })}`;
}
