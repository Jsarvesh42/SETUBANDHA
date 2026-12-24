import re

# Expected scholar cohort roster (full_name, email) transcribed from the cohort CSV.
# Intentionally excludes all passwords.
EXPECTED_SCHOLAR_ROSTER = [
    ("Adarsh Dubey", "adarshsamved@sanskrit.ac.in"),
    ("Amritha R", "amritha.csu@sanskrit.ac.in"),
    ("Anirudhan SPG", "aniruddhan.spg@sanskrit.ac.in"),
    ("Ashruth Suryanarayanan", "ashruthsuryanarayanan@sanskrit.ac.in"),
    ("B S Priyavratha", "priyavrathakrishna@sanskrit.ac.in"),
    ("Bhrugu S Devaratha", "bhrugu.sharma@sanskrit.ac.in"),
    ("Bibek Paudel", "bibekpaudel@sanskrit.ac.in"),
    ("Devki Sahu", "asmidevki@sanskrit.ac.in"),
    ("Dilip Adhikari", "dilipadhikari@sanskrit.ac.in"),
    ("Hari Hara Raghavendran", "hariraghaven@sanskrit.ac.in"),
    ("Hardik Joshi", "hardikjoshi@sanskrit.ac.in"),
    ("Hariwansh Joshi", "harivanshjoshi@sanskrit.ac.in"),
    ("J Vasudeva", "jvasudeva@sanskrit.ac.in"),
    ("K.V Yamini", "yaminikasireddy@sanskrit.ac.in"),
    ("Madhwanatha Kanugovi", "madhwanathak@sanskrit.ac.in"),
    ("Ananda Thirtha", "anandathirtha@sanskrit.ac.in"),
    ("Nandish Setubandha", "nandish@sanskrit.ac.in"),
    ("Naveen Setubandha", "navrajarya@sanskrit.ac.in"),
    ("Pranjal Jain", "jainpranjal@sanskrit.ac.in"),
    ("Preetam Sanglikar", "preetamsanglikar@sanskrit.ac.in"),
    ("Ritambhara Shastri", "shastriritambhara10@sanskrit.ac.in"),
    ("Rohit Kumar", "kumarrohit@sanskrit.ac.in"),
    ("Ruchita Panchbhai", "panchbhai.ruchita@sanskrit.ac.in"),
    ("S Guruprasad", "s.guruprasad@sanskrit.ac.in"),
    ("Sarvesh Joshi", "sarveshjoshi@sanskrit.ac.in"),
    ("Sasvat Arya", "ashashwat@sanskrit.ac.in"),
    ("Saurabh Kulkarni", "saurabh.kulkarni@sanskrit.ac.in"),
    ("Janardan Shastri", "janardanshastri@sanskrit.ac.in"),
    ("Yagyadutta Shastri", "yagyashastri@sanskrit.ac.in"),
    ("Shaurya Pandey", "shauryapandey@gmail.com"),
    ("Shrivatsa J", "shrivatsa.j@sanskrit.ac.in"),
    ("Shwetha Nandini M", "shwethanandini@sanskrit.ac.in"),
    ("Srinivas Gurubheem Joshi", "srinivasgurubheemjoshi@sanskrit.ac.in"),
    ("Tejas Srinivasan", "tejas.csu@sanskrit.ac.in"),
    ("Yathish K R", "acharya.yathish@sanskrit.ac.in"),
]


def normalize_person_name(name):
    """Normalize a person's full name for case/punctuation-insensitive roster matching."""
    cleaned = re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()
    return re.sub(r"\s+", " ", cleaned)
