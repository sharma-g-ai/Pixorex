import { errorMessage } from '../../api/client'
import { useCancelInvite, useResendInvite, type Invite } from '../../api/invites'
import { inviteNotice } from './inviteNotice'

export interface Notice {
  text: string
  error?: boolean
}

/**
 * Resend and cancel for invite rows. Resending says whether the email went out (the page does
 * not show it otherwise); cancelling says nothing, as the invite leaves the list. Errors are
 * always shown.
 */
export function useInviteActions(onNotice: (notice: Notice) => void) {
  const resend = useResendInvite()
  const cancel = useCancelInvite()

  const run = (action: Promise<unknown>, success?: string) =>
    action
      .then(() => {
        if (success) onNotice({ text: success })
      })
      .catch((err: unknown) => onNotice({ text: errorMessage(err), error: true }))

  return {
    busy: resend.isPending || cancel.isPending,
    resend: (invite: Invite) =>
      void resend
        .mutateAsync(invite.invite_id)
        .then((result) => onNotice(inviteNotice(invite.email, result.email_sent, true)))
        .catch((err: unknown) => onNotice({ text: errorMessage(err), error: true })),
    cancel: (invite: Invite) => void run(cancel.mutateAsync(invite.invite_id)),
  }
}
