import importlib

# CHANGE THIS to the agent file you want to inspect
MODULE_NAME = "assistant"        # or "travel" / "flight" / "hotel"
FUNCTION_NAME = "create_app"     # all your agents use create_app()

def main():
    print(f"\n🔍 Loading module: {MODULE_NAME}.py")
    
    try:
        module = importlib.import_module(MODULE_NAME)
    except Exception as e:
        print(f"❌ Could not import module '{MODULE_NAME}': {e}")
        return

    if not hasattr(module, FUNCTION_NAME):
        print(f"❌ Module '{MODULE_NAME}' does not contain {FUNCTION_NAME}()")
        return

    print(f"➡ Creating application using {FUNCTION_NAME}()...")
    app = getattr(module, FUNCTION_NAME)()

    print("\n=== EXPOSED ROUTES ===")
    for route in app.routes:
        print(f"PATH: {route.path:<20} METHODS: {route.methods}")
    print("=======================\n")


if __name__ == "__main__":
    main()
