# Changes — social_media/facebook

New files added:
- `src/facebook_profile_data.py` — profile scraper script
- `src/facebook_profile_scheduler.py` — profile scraper scheduler
- `config/facebook_profile.json` — profile scraper config (list of monitored profiles)

Updated files:
- `utils/FacebookPipelineRunLogger.py` — updated to support both the keyword scraper and the profile scraper
- `src/facebook_data.py` — updated to log pipeline runs to the database
- `src/facebook_profile_data.py` — updated to log pipeline runs to the database
- `.gitignore` — updated to protect `facebook_profile.json`'s API token
