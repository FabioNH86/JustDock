// Fetch a structure from the RCSB PDB (through the fetch_pdb view) and use it
// as the protein file. The downloaded file is put into the upload form's file
// input, so pocket prediction and job submission work the same as for an
// uploaded file.
function fetchFromPdb(event) {
    if (event) event.preventDefault();

    var input = document.getElementById('pdbIdInput');
    var button = document.getElementById('fetchPdbBtn');
    var fetching = document.getElementById('fetchingPdb');
    var message = document.getElementById('fetchPdbMessage');

    var pdbId = input.value.trim().toUpperCase();
    message.innerHTML = '';
    message.classList.remove('is-error');

    if (!/^[0-9][A-Z0-9]{3}$/.test(pdbId)) {
        message.classList.add('is-error');
        message.textContent = 'A PDB ID has 4 characters and starts with a digit, e.g. 1HSG.';
        return;
    }

    button.disabled = true;
    fetching.style.display = 'flex';

    fetch('/fetch_pdb/?pdb_id=' + encodeURIComponent(pdbId), {
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
    })
    .then(response => response.json())
    .then(data => {
        fetching.style.display = 'none';
        button.disabled = false;

        if (data.status !== 'success') {
            message.classList.add('is-error');
            message.textContent = data.message || 'The structure could not be fetched.';
            return;
        }

        // Put the downloaded file into the upload form
        var file = new File([data.content], data.filename, { type: 'chemical/x-pdb' });
        var transfer = new DataTransfer();
        transfer.items.add(file);
        document.getElementById('id_protein_file').files = transfer.files;
        document.getElementById('id_protein_name').value = data.pdb_id;

        message.textContent = 'Downloaded ' + data.filename + '. Preparing protein…';

        // Same processing as an uploaded file (submit_protein_form.js)
        submitProteinForm();
    })
    .catch(error => {
        fetching.style.display = 'none';
        button.disabled = false;
        message.classList.add('is-error');
        message.textContent = 'Could not reach the server. Please try again.';
        console.error('Error:', error);
    });
}
