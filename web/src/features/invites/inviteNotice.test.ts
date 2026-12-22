import { describe, expect, it } from 'vitest'
import { inviteNotice } from './inviteNotice'

describe('inviteNotice', () => {
  it('GIVEN the email went out THEN says sent, as information', () => {
    expect(inviteNotice('a@ppg.com', true)).toEqual({
      text: 'Invite sent to a@ppg.com. The link is valid for 24 hours.',
    })
    expect(inviteNotice('a@ppg.com', true, true)).toEqual({
      text: 'Invite sent again to a@ppg.com.',
    })
  })

  it('GIVEN the email did not go out THEN never says sent, and is an error', () => {
    for (const again of [false, true]) {
      const notice = inviteNotice('a@ppg.com', false, again)
      expect(notice.error).toBe(true)
      expect(notice.text).not.toMatch(/Invite sent/)
      expect(notice.text).toBe(
        'The invite for a@ppg.com is saved, but the email could not be sent. Check the address, then use Resend.',
      )
    }
  })
})
