import subprocess
import os
import sys
from datetime import datetime
from apscheduler.schedulers.blocking import BlockingScheduler

def run_instagram_script():
    print("--------------------------------------------------")
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Executing scheduled task: instagram.py")
    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instagram.py")
    try:
        # Run the instagram.py script using the same Python executable
        subprocess.run([sys.executable, script_path], check=True)
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Scheduled task finished successfully.")
    except subprocess.CalledProcessError as e:
        print(f"Error running instagram.py: {e}")
    print("--------------------------------------------------\n")

if __name__ == "__main__":
    scheduler = BlockingScheduler()
    
    # Schedule the job to run every 30 minutes
    scheduler.add_job(run_instagram_script, 'interval', minutes=30)
    
    print("Starting APScheduler... instagram.py will run every 30 minutes.")
    
    # Run it immediately upon starting the scheduler (optional)
    run_instagram_script()
    
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        print("Scheduler stopped.")
