import subprocess
import os
import sys
import json
import math
from datetime import datetime
from apscheduler.schedulers.blocking import BlockingScheduler

CONFIG_FILE = os.path.join(os.path.dirname(__file__), "..", "config", "profiles.json")
SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "monitor_profiles.py")

def get_total_profiles():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)
            profiles = [p for p in config.get("profiles", []) if p.get("enabled", True)]
            return len(profiles)
    except Exception:
        return 0

def run_monitor_profiles():
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Running monitor_profiles.py...")
    try:
        subprocess.run([sys.executable, SCRIPT_PATH], check=True)
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Finished running monitor_profiles.py.")
    except subprocess.CalledProcessError as e:
        print(f"Error running monitor_profiles.py: {e}")

class DailyProfileScheduler:
    def __init__(self, scheduler):
        self.scheduler = scheduler
        self.current_job_id = "intra_day_monitor"
        self.runs_completed = 0
        self.runs_required = 0
        
    def start_daily_cycle(self):
        print(f"\n{'='*50}")
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] --- Starting new 24-hour cycle ---")
        total_profiles = get_total_profiles()
        if total_profiles == 0:
            print("No enabled profiles found in profiles.json. Waiting for next cycle.")
            return

        # monitor_profiles.py processes 2 profiles per run.
        # We need to run it math.ceil(total_profiles / 2) times to cover all of them.
        self.runs_required = math.ceil(total_profiles / 2)
        self.runs_completed = 0
        
        print(f"Total profiles to monitor: {total_profiles}")
        print(f"Required runs today: {self.runs_required} (2 profiles per run)")
        
        # Run the very first batch immediately
        self.execute_run()
        
        # If we need more runs to complete the cycle today, schedule them.
        # Spacing them out every 30 minutes is usually safe for Instagram scraping.
        interval_minutes = 30
        
        if self.runs_completed < self.runs_required:
            print(f"Scheduling the remaining {self.runs_required - self.runs_completed} runs every {interval_minutes} minutes.")
            self.scheduler.add_job(
                self.execute_run, 
                'interval', 
                minutes=interval_minutes, 
                id=self.current_job_id,
                replace_existing=True
            )
        else:
            print("All profiles processed in a single run. Waiting for the next 24-hour cycle.")
            print(f"{'='*50}\n")
            
    def execute_run(self):
        run_monitor_profiles()
        self.runs_completed += 1
        print(f"Completed run {self.runs_completed}/{self.runs_required} for today.")
        
        if self.runs_completed >= self.runs_required:
            print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] All profiles processed for today.")
            print(f"Stopping intra-day scheduled task until next 24hr cycle.")
            print(f"{'='*50}\n")
            try:
                self.scheduler.remove_job(self.current_job_id)
            except Exception:
                pass

if __name__ == "__main__":
    # Create the BlockingScheduler
    scheduler = BlockingScheduler()
    daily_scheduler = DailyProfileScheduler(scheduler)
    
    # Schedule the master daily cycle to trigger every 24 hours
    scheduler.add_job(daily_scheduler.start_daily_cycle, 'interval', hours=24)
    
    print("Starting APScheduler for monitor_profiles...")
    print("It will process all profiles over several runs today, then pause until the next day.")
    
    # Start the first daily cycle immediately
    daily_scheduler.start_daily_cycle()
    
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        print("Scheduler stopped.")
