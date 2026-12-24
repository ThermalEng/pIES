# Monthly Typical-Day Price Generator (`ies.data_generator.monthly_tou@2.0.0`)

Deterministic calendar-month typical-day price series generator that expands 12 monthly daily `ies.device-data@1.0.0` (`data_raw`) curves into a full-horizon (`data_full`) `ies.device-data@1.0.0` CSV aligned with the project baseline calendar (including leap-year Feb 29 reusing Month 2).

## Parameters

- `unit`: Target output price unit (compatible energy denominators within the same currency are converted automatically; cross-currency conversion is forbidden).
- `annual_escalation`: Optional compound annual escalation across operating years.
- `month_1` – `month_12`: Referenced single-day (`24`/`48`/`96` steps) `ies.device-data` (`data_raw`) datasets for Gregorian calendar months 1–12 (multiple months may reuse the same dataset).
