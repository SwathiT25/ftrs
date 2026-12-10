import subprocess
from datetime import datetime
from pathlib import Path
from apscheduler.schedulers.blocking import BlockingScheduler

BASE_DIR = Path(__file__).resolve().parent.parent

def run_facebook_profile_monitor():
    start_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"\n[{start_time}] Starting facebook_profile_data.py execution...")

    script_path = BASE_DIR / "src" / "facebook_profile_data.py"

    try:
        # Running the script from the project root so paths resolve consistently
        subprocess.run(["python", str(script_path)], cwd=str(BASE_DIR), check=True)

        end_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(f"[{end_time}] Successfully completed facebook_profile_data.py execution.\n")
    except subprocess.CalledProcessError as e:
        error_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(f"[{error_time}] Error executing facebook_profile_data.py: {e}\n")
    except Exception as e:
        error_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(f"[{error_time}] Unexpected error: {e}\n")

if __name__ == "__main__":
    scheduler = BlockingScheduler()

    # Schedule the job to run every 30 minutes
    scheduler.add_job(run_facebook_profile_monitor, 'interval', minutes=30)

    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Facebook Profile APScheduler started. The script will run every 30 minutes.")

    # Run the script immediately when the scheduler starts
    run_facebook_profile_monitor()

    try:
        # Start the scheduler
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        print("\nScheduler stopped.")
