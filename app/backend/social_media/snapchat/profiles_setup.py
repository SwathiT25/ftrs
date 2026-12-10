import sys
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

def main():
    print("Snapchat Profile Setup Helper")
    print("-----------------------------")
    print("Select a profile to log in:")
    print("1) snapchat_001 (profiles/snapchat_001)")
    print("2) snapchat_002 (profiles/snapchat_002)")
    
    choice = input("Enter choice (1 or 2): ").strip()
    if choice == '1':
        profile_name = "snapchat_001"
    elif choice == '2':
        profile_name = "snapchat_002"
    else:
        print("Invalid choice.")
        sys.exit(1)
        
    profile_dir = Path("profiles") / profile_name
    profile_dir.mkdir(parents=True, exist_ok=True)
    
    print(f"\nLaunching Chromium in visible mode with user data directory: {profile_dir}")
    print("Please log in manually on the browser window that opens.")
    print("When you are finished logging in and see your home feed, press ENTER in this terminal to save and close.")
    
    with sync_playwright() as p:
        try:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir.resolve()),
                headless=False
            )
            page = context.new_page()
            page.goto("https://www.snapchat.com")
            
            input("\n---> Press Enter here AFTER you have successfully logged in in the browser window <---")
            
            context.close()
            print(f"\nSession state for {profile_name} saved successfully!")
        except Exception as e:
            print(f"\nAn error occurred: {e}")

if __name__ == "__main__":
    main()
