import type { NotificationKind } from '../../api/notifications'
import type { DashboardRole } from '../../app/access'

/** Where an alert takes each admin (canvas EA 24, BU 04). */
export function notificationPath(kind: NotificationKind, role: DashboardRole): string {
  const ea = role === 'enterprise_admin'
  switch (kind) {
    case 'unit_no_bu_admin':
      return ea ? '/bu-admins' : '/home'
    case 'invite_expired':
      return ea ? '/bu-admins' : '/technicians'
    case 'export_ready':
    default:
      return '/scans'
  }
}
