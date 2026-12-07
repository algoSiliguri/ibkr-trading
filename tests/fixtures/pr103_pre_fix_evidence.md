| Criterion | Status | Evidence |
|---|---|---|
| AC1 | met | `test_store_round_trip_keeps_decimals_and_aware_session_open`, `test_both_series_have_their_own_store`, `test_requests_are_paced_across_symbols`, `test_rerun_with_nothing_new_makes_no_request`, `test_rerun_requests_only_the_new_tail_and_keeps_old_bars`, `test_adjusted_series_is_refetched_whole_when_extended_so_one_dividend_basis_is_used`. Real run pending. |
| AC2 | met | `test_missing_member_days_counted_per_symbol_and_in_total`, `test_gap_limit_applies_to_days_missing_either_series`, `test_gap_inside_covered_range_is_not_filled_or_refetched`, `test_duplicate_bars_for_a_session_are_refused_not_merged`. Real numbers pending. |
| AC3 | met | `test_unservable_symbol_is_marked_with_reason_and_others_are_fetched`, `test_generic_history_error_162_is_retryable_not_unservable`, `test_transient_error_is_a_failure_not_unservable`, `test_contracts_file_is_replaced_not_truncated`. |
| AC4 | not met | **Not met**: Gateway history down. |
| AC5 | met | `tests/test_safety.py` passes; `test_non_paper_port_refused_before_any_request`. |
