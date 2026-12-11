# app 
import streamlit as st
import random
from utils import login
from comps import admin_dashboard, staff_dashboard

def show_login():
    """Render the login screen."""
    st.title("User Login")

    username = st.text_input("Username")
    password = st.text_input("Password", type="password")

    if st.button("Login"):
        if login(username, password):
            st.success("Login successful!")
            st.rerun()
        else:
            st.error("Invalid username or password")

def show_dashboard():
    """Display dashboard based on user role."""
    role = st.session_state.get("user_role")

    st.sidebar.title("Dashboard Navigation")

  
    if role == "admin":
        sections = ["Health", "Register", "User List", "Remove User", "Placeholder"]
    else:  
        sections = ["Health", "Chat", "Test Data", "Product Owner", "User Story", "Email Draft", "HPDM Test", "Register"]

    selected_section = st.sidebar.selectbox("Options", sections, index=0)

    st.sidebar.markdown("---")
    if st.sidebar.button("Logout"):
        st.session_state.clear()
        st.rerun()

    # Render dashboards based on selection
    if role == "admin":
        admin_dashboard(selected_section)
    elif role == "staff":
        staff_dashboard(selected_section)
    else:
        st.error("Unauthorized role detected. Please log in again.")
        st.session_state.clear()
        st.rerun()

def main():
    """Main entry point."""
    if "thread_id" not in st.session_state:
        st.session_state.thread_id = str(random.randint(100000, 999999))
    if "auth_token" not in st.session_state:
        st.session_state["auth_token"] = None
    if "user_role" not in st.session_state:
        st.session_state["user_role"] = None

    if st.session_state["auth_token"] is None:
        show_login()
    else:
        show_dashboard()

if __name__ == "__main__":
    main()