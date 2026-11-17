UPDATE tracks
SET popularity_region = 'US / Canada'
WHERE popularity_region IN ('Canada', 'US/Canada', 'USA / Canada');

UPDATE settings
SET value_json = '"US / Canada"'
WHERE key = 'popularity_region'
  AND value_json IN ('"Canada"', '"US/Canada"', '"USA / Canada"');
