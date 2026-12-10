-- Fill name / location / carrier / region for both test numbers. Safe to re-run.

UPDATE truecaller_numbers SET
  caller_name = 'Test User India',
  location    = 'Karnataka, India',
  region_geo  = 'Karnataka',
  carrier     = 'Airtel',
  line_type   = 'Mobile',
  category    = 'general'
WHERE e164 = '+919876543210';

UPDATE truecaller_numbers SET
  caller_name = 'Apple Customer Support',
  location    = 'California, United States',
  region_geo  = 'California',
  carrier     = 'AT&T',
  line_type   = 'Fixed line or mobile',
  category    = 'business'
WHERE e164 = '+14155552671';

SELECT e164, caller_name, location, carrier, line_type, category, country_name
FROM truecaller_numbers
ORDER BY e164;
