import 'dart:async';

import 'package:flutter/material.dart';

import '../../core/api_exception.dart';
import '../../core/theme.dart';
import 'scan_models.dart';

/// Under the box of the field scans are counted by: values other scans already have, so the
/// same batch isn't written in two ways. Asked while the box is being typed in, online only;
/// without a connection nothing is listed and the value is typed by hand.
class UsedValues extends StatefulWidget {
  const UsedValues({super.key, required this.controller, required this.suggest, required this.onPick, required this.child});
  final TextEditingController controller;
  final Future<List<CountValue>> Function(String typed) suggest;
  final ValueChanged<String> onPick;

  /// The text box writing to [controller].
  final Widget child;

  @override
  State<UsedValues> createState() => _UsedValuesState();
}

class _UsedValuesState extends State<UsedValues> {
  static const _pause = Duration(milliseconds: 300);

  List<CountValue> _found = const [];
  bool _focused = false;
  String? _asked;
  Timer? _timer;

  @override
  void initState() {
    super.initState();
    widget.controller.addListener(_typed);
  }

  @override
  void dispose() {
    _timer?.cancel();
    widget.controller.removeListener(_typed);
    super.dispose();
  }

  /// The controller also tells when only the cursor moved: the text is compared.
  void _typed() {
    if (!_focused || widget.controller.text.trim() == _asked) return;
    _timer?.cancel();
    _timer = Timer(_pause, _ask);
  }

  void _focusChanged(bool focused) {
    setState(() => _focused = focused);
    if (focused) {
      unawaited(_ask());
    } else {
      _timer?.cancel();
    }
  }

  Future<void> _ask() async {
    final typed = widget.controller.text.trim();
    _asked = typed;
    List<CountValue> found;
    try {
      found = await widget.suggest(typed);
    } on ApiException {
      found = const []; // a help only: the value can always be typed
      if (_asked == typed) _asked = null; // ask again on the next key
    }
    // A slow answer to an earlier text never replaces the latest one.
    if (mounted && widget.controller.text.trim() == typed) setState(() => _found = found);
  }

  @override
  Widget build(BuildContext context) {
    final typed = widget.controller.text.trim();
    final shown = _found.where((v) => v.value != typed).toList();
    return Focus(
      canRequestFocus: false,
      skipTraversal: true,
      onFocusChange: _focusChanged,
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        widget.child,
        if (_focused && shown.isNotEmpty)
          Container(
            key: const Key('used-values'),
            margin: const EdgeInsets.only(top: 6),
            clipBehavior: Clip.antiAlias,
            decoration: BoxDecoration(
              color: Colors.white,
              borderRadius: BorderRadius.circular(8),
              border: Border.all(color: Brand.lineSoft),
            ),
            child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              const Padding(
                padding: EdgeInsets.fromLTRB(12, 8, 12, 2),
                child: Text('Already used: tap to choose', style: TextStyle(fontSize: 11, color: Brand.hint)),
              ),
              for (final v in shown)
                Material(
                  color: Colors.white,
                  child: InkWell(
                    onTap: () => widget.onPick(v.value),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
                      child: Row(children: [
                        Expanded(child: Text(v.value, style: const TextStyle(fontSize: 14, fontWeight: FontWeight.w600))),
                        Text(v.count == 1 ? '1 scan' : '${v.count} scans',
                            style: const TextStyle(fontSize: 11.5, color: Brand.hint)),
                      ]),
                    ),
                  ),
                ),
            ]),
          ),
      ]),
    );
  }
}
