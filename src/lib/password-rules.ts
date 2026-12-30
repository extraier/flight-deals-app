/**
 * One password rule for every place where a member chooses a password.
 * It is only checked for new passwords: members with an older one keep signing in.
 *
 * The special characters are the ones Firebase counts, so the same rule can be
 * enforced in the console (Authentication → Settings → Password policy).
 */
export const MIN_PASSWORD_LENGTH = 8

const UPPERCASE = /[A-Z]/
const SPECIAL = /[\^$*.[\]{}()?"!@#%&/\\,><':;|_~]/

export interface PasswordChecks {
  length: boolean
  uppercase: boolean
  special: boolean
}

export function checkPassword(password: string): PasswordChecks {
  return {
    length: password.length >= MIN_PASSWORD_LENGTH,
    uppercase: UPPERCASE.test(password),
    special: SPECIAL.test(password),
  }
}

export function isPasswordAllowed(password: string): boolean {
  return Object.values(checkPassword(password)).every(Boolean)
}

export type PasswordProblem = "rules" | "mismatch"

export function passwordProblem(password: string, confirmation: string): PasswordProblem | null {
  if (!isPasswordAllowed(password)) return "rules"
  if (password !== confirmation) return "mismatch"
  return null
}

/** Live hint: stays quiet while the second entry matches what was typed so far. */
export function showMismatchHint(password: string, confirmation: string): boolean {
  return confirmation.length > 0
    && confirmation !== password
    && !password.startsWith(confirmation)
}
