@echo off
echo 🚀 Starting A2A Agents...

start cmd /k "python registry.py"
timeout /t 2
start cmd /k "python assistant.py"
timeout /t 2
start cmd /k "python travel.py"
timeout /t 2
start cmd /k "python flight.py"
timeout /t 2
start cmd /k "python hotel.py"

echo ✅ All agents launched.
echo Open a new terminal and run: streamlit run app.py
pause
