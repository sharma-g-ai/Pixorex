import type { Notice } from './useInviteActions'

/**
 * What to say once the API has tried to email an invite (contracts 1.8, 1.10, 1.13, 1.17).
 * When the email did not go out, the invite is still saved, so the admin is told to check the
 * address and use Resend rather than being told it was sent.
 */
export function inviteNotice(email: string, sent: boolean, again = false): Notice {
  if (sent) {
    return {
      text: again
        ? `Invite sent again to ${email}.`
        : `Invite sent to ${email}. The link is valid for 24 hours.`,
    }
  }
  return {
    text: `The invite for ${email} is saved, but the email could not be sent. Check the address, then use Resend.`,
    error: true,
  }
}
