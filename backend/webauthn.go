package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"net/http"

	"github.com/go-webauthn/webauthn/protocol"
	"github.com/go-webauthn/webauthn/webauthn"
)

// beginResponse is the "begin" half of both ceremonies. RequestJSON is a raw
// PublicKeyCredentialCreationOptionsJSON / PublicKeyCredentialRequestOptionsJSON
// that the app hands to Credential Manager unchanged, so keep it a verbatim JSON
// object rather than a string or a struct you re-model.
//
// CeremonyID is how this demo pins the challenge server side without a cookie.
// If your service already has a cache or table for pending ceremonies, use it;
// the restore login in particular begins on a device that has no session and no
// cookie jar worth the name.
type beginResponse struct {
	CeremonyID  string          `json:"ceremonyId"`
	RequestJSON json.RawMessage `json:"requestJson"`
}

// finishRequest is the "finish" half: the RegistrationResponseJSON /
// AuthenticationResponseJSON that Credential Manager produced, forwarded byte
// for byte. The app parses none of it, and neither should yours.
type finishRequest struct {
	CeremonyID string          `json:"ceremonyId"`
	Credential json.RawMessage `json:"credential"`
}

// Register a discoverable credential without prompting the user on the source device.
func (s *Server) handleRestoreRegisterBegin(w http.ResponseWriter, _ *http.Request, u *User, _ *AuthSession) {
	creation, session, err := s.wa.BeginMediatedRegistration(u, protocol.MediationConditional,
		webauthn.WithConveyancePreference(protocol.PreferNoAttestation),
		webauthn.WithAuthenticatorSelection(protocol.AuthenticatorSelection{
			ResidentKey:        protocol.ResidentKeyRequirementRequired,
			RequireResidentKey: protocol.ResidentKeyRequired(),
			UserVerification:   protocol.VerificationDiscouraged,
		}))
	if err != nil {
		writeError(w, http.StatusInternalServerError, "could not start registration: "+err.Error())
		return
	}

	requestJSON, err := json.Marshal(creation.Response)
	if err != nil {
		writeError(w, http.StatusInternalServerError, err.Error())
		return
	}

	ceremony := s.store.PutCeremony(KindRestore, u.ID, session, s.cfg.CeremonyTTL)
	writeJSON(w, http.StatusOK, beginResponse{CeremonyID: ceremony.ID, RequestJSON: requestJSON})
}

func (s *Server) handleRestoreRegisterFinish(w http.ResponseWriter, r *http.Request, u *User, _ *AuthSession) {
	var req finishRequest
	if !decodeJSON(w, r, &req) {
		return
	}

	ceremony, err := s.store.TakeCeremony(req.CeremonyID)
	if err != nil {
		writeError(w, http.StatusBadRequest, "unknown or expired ceremony")
		return
	}
	if ceremony.Kind != KindRestore || !bytes.Equal(ceremony.UserID, u.ID) {
		writeError(w, http.StatusBadRequest, "ceremony does not belong to this request")
		return
	}

	parsed, err := protocol.ParseCredentialCreationResponseBody(bytes.NewReader(req.Credential))
	if err != nil {
		writeError(w, http.StatusBadRequest, "could not parse registration response: "+describe(err))
		return
	}

	credential, err := s.wa.CreateCredential(u, ceremony.Session, parsed)
	if err != nil {
		writeError(w, http.StatusBadRequest, "registration verification failed: "+describe(err))
		return
	}

	stored := s.store.ReplaceRestoreCredential(u, *credential)
	s.log.Info("Restore Key registered", "user", u.Username, "credential", stored.ID())
	writeJSON(w, http.StatusOK, registerResponse{CredentialID: stored.ID(), User: s.viewOf(u)})
}

func (s *Server) handleRestoreLoginBegin(w http.ResponseWriter, _ *http.Request) {
	assertion, session, err := s.wa.BeginDiscoverableLogin(webauthn.WithUserVerification(protocol.VerificationDiscouraged))
	if err != nil {
		writeError(w, http.StatusInternalServerError, err.Error())
		return
	}

	requestJSON, err := json.Marshal(assertion.Response)
	if err != nil {
		writeError(w, http.StatusInternalServerError, err.Error())
		return
	}

	ceremony := s.store.PutCeremony(KindRestore, nil, session, s.cfg.CeremonyTTL)
	writeJSON(w, http.StatusOK, beginResponse{CeremonyID: ceremony.ID, RequestJSON: requestJSON})
}

func (s *Server) takeAssertion(w http.ResponseWriter, r *http.Request) (*protocol.ParsedCredentialAssertionData, *Ceremony) {
	var req finishRequest
	if !decodeJSON(w, r, &req) {
		return nil, nil
	}

	ceremony, err := s.store.TakeCeremony(req.CeremonyID)
	if err != nil || ceremony.Kind != KindRestore {
		writeError(w, http.StatusBadRequest, "unknown or expired ceremony")
		return nil, nil
	}

	parsed, err := protocol.ParseCredentialRequestResponseBody(bytes.NewReader(req.Credential))
	if err != nil {
		writeError(w, http.StatusBadRequest, "could not parse assertion: "+describe(err))
		return nil, nil
	}
	return parsed, ceremony
}

// handleRestoreRevoke drops the account's Restore Key. Give yourself this
// endpoint: the app calls it on sign-out, in the same breath as it clears the
// device's copy, and without it a signed-out phone can still hand the account to
// whatever device inherits its backup.
func (s *Server) handleRestoreRevoke(w http.ResponseWriter, _ *http.Request, u *User, _ *AuthSession) {
	revoked := s.store.RevokeCredentialsOfKind(u, KindRestore)
	s.log.Info("Restore Keys revoked", "user", u.Username, "credentials", revoked)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleRestoreLoginFinish(w http.ResponseWriter, r *http.Request) {
	parsed, ceremony := s.takeAssertion(w, r)
	if parsed == nil {
		return
	}

	waUser, err := s.discoverUser(parsed.RawID, parsed.Response.UserHandle)
	if err != nil {
		writeError(w, http.StatusUnauthorized, "unknown Restore Key")
		return
	}
	user := waUser.(*User)

	stored, err := s.store.FindCredential(user, parsed.RawID)
	if err != nil || stored.Kind != KindRestore {
		writeError(w, http.StatusUnauthorized, "credential is not a Restore Key")
		return
	}

	// s.cfg.RPOrigins is what makes any of this work on Android: the origin in
	// clientDataJSON is android:apk-key-hash:<...>, not https://<rpId>. See
	// apkKeyHashOrigin in config.go, which is the usual culprit when a FIDO
	// library rejects an Android assertion for an origin mismatch.
	err = parsed.Verify(
		ceremony.Session.Challenge,
		s.cfg.RPID,
		"", // no legacy FIDO AppID
		s.cfg.RPOrigins,
		nil, // no top origins: this is never a cross-origin ceremony
		protocol.TopOriginExplicitVerificationMode,
		false, // cross-origin not allowed
		false, // user verification not required
		s.cfg.RestoreRequireUserPresence,
		stored.Credential.PublicKey,
	)
	if err != nil {
		writeError(w, http.StatusUnauthorized, "Restore Key verification failed: "+describe(err))
		return
	}

	// A backup image can be copied. Deleting the credential here means
	// the second device to present it gets a 401. Do it before you issue the
	// session, and do it even if what follows fails — a Restore Key that
	// survives its own redemption is a reusable one.
	//
	// The response names the key that died so the app can drop its local copy
	// and register a replacement for the next transfer.
	revoked := stored.ID()
	s.store.RevokeCredential(user, revoked)

	sess := s.store.IssueSession(user, "restore", s.cfg.SessionTTL)
	s.log.Info("zero-tap sign-in", "user", user.Username, "revokedCredential", revoked)
	writeJSON(w, http.StatusOK, authResponse{
		Token:               sess.Token,
		Method:              sess.Method,
		User:                s.viewOf(user),
		RevokedCredentialID: revoked,
	})
}

// ----------------------------------------------------------------- shared

// discoverUser resolves the account behind a discoverable assertion, preferring
// the user handle and falling back to the credential ID.
func (s *Server) discoverUser(rawID, userHandle []byte) (webauthn.User, error) {
	if len(userHandle) > 0 {
		if u, err := s.store.UserByID(userHandle); err == nil {
			return u, nil
		}
	}
	u, err := s.store.UserByCredentialID(rawID)
	if err != nil {
		return nil, err
	}
	return u, nil
}

// describe unwraps go-webauthn errors so the app's on-screen log can say why a
// ceremony failed. Invaluable while you are bringing an integration up, and the
// first thing to delete before you ship: it hands an unauthenticated caller a
// running commentary on your verification.
func describe(err error) string {
	var protoErr *protocol.Error
	if errors.As(err, &protoErr) {
		msg := protoErr.Details
		if protoErr.DevInfo != "" {
			msg += " (" + protoErr.DevInfo + ")"
		}
		return msg
	}
	return err.Error()
}
