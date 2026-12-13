import logging

# Keep retry warnings out of the test output unless a test captures them.
logging.getLogger("companion").addHandler(logging.NullHandler())
