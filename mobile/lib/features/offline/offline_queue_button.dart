import 'package:flutter/material.dart';

import 'offline_sync.dart';

/// Home header button for "Saved on this phone", with how many scans are still waiting.
class OfflineQueueButton extends StatelessWidget {
  const OfflineQueueButton({super.key, required this.sync, required this.userId, required this.onOpen});
  final OfflineSync sync;
  final String userId;
  final VoidCallback onOpen;

  @override
  Widget build(BuildContext context) => ValueListenableBuilder<int>(
        valueListenable: sync.changes,
        builder: (context, _, _) => FutureBuilder<int>(
          future: sync.runtime.store.countOpen(userId),
          builder: (context, snap) {
            final n = snap.data ?? 0;
            return IconButton(
              tooltip: 'Saved on this phone',
              onPressed: onOpen,
              icon: Badge(
                isLabelVisible: n > 0,
                label: Text('$n'),
                child: const Icon(Icons.cloud_upload_outlined, color: Colors.white),
              ),
            );
          },
        ),
      );
}
